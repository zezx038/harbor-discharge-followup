"""Transactional intake and staff actions. No fuzzy matching or automatic outreach."""

import re
from datetime import UTC, datetime
from hashlib import sha256
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from .adt import parse
from .deadlines import calculate
from .storage import audit, practice

CONTACTABLE = ("open", "unreachable")
ACTIVE = ("open", "unreachable", "coordination", "review")
ATTEMPTS = ("voicemail", "no_answer", "contacted")


class Invalid(ValueError):
    """Fixed messages that can safely be shown to staff."""


def locked_patient(c, facility, mrn):
    return c.execute(
        "SELECT * FROM patients WHERE facility=%s AND mrn=%s FOR UPDATE",
        (facility, mrn),
    ).fetchone()


def ingest(c, raw, actor, *, received=None, config=None):
    if len(raw.encode("utf-8")) > 65536:
        raise Invalid("Message exceeds 64 KiB.")
    try:
        n = parse(raw)
    except ValueError:
        raise Invalid(
            "Invalid ADT. See the demo profile for accepted messages."
        ) from None
    if raw.split("|", 12)[10] != "T":
        raise Invalid("Only test messages with MSH-11 set to T are accepted.")
    cfg = config or practice()
    received = received or datetime.now(UTC)
    if received.utcoffset() is None:
        raise Invalid("The receipt time needs a UTC offset.")
    today = received.astimezone(ZoneInfo(cfg.dates.zone)).date()
    # Do not retain source messages. Normalize line endings before deduplication.
    digest = sha256(
        raw.replace("\r\n", "\n").replace("\r", "\n").strip("\n").encode()
    ).hexdigest()
    key = (n.facility, n.message_id)
    ins = c.execute(
        """INSERT INTO messages(facility,message_id,digest,mrn,visit,kind,received)
                       VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING message_id""",
        (*key, digest, n.mrn, n.visit, n.event, received),
    ).fetchone()
    if not ins:
        old = c.execute(
            "SELECT * FROM messages WHERE facility=%s AND message_id=%s", key
        ).fetchone()
        if old["digest"] != digest:
            raise Invalid(
                "Conflicting message ID. Check the source before resubmitting."
            )
        return old["episode"], "Already processed. No dates changed."

    p = locked_patient(c, n.facility, n.mrn)

    def finish(event, eid=None, issue=None, **details):
        c.execute(
            "UPDATE messages SET episode=%s, issue=%s WHERE facility=%s AND message_id=%s",
            (eid, issue, *key),
        )
        audit(
            c,
            actor,
            event,
            eid,
            message=n.message_id,
            kind=n.event,
            issue=issue,
            **details,
        )
        return eid, issue or event

    if not p:
        return finish("Review required", issue="Unmatched facility and patient ID")
    if p["deceased"]:
        return finish("Suppressed for deceased patient")
    old = c.execute(
        "SELECT * FROM episodes WHERE patient=%s AND visit=%s FOR UPDATE",
        (p["id"], n.visit),
    ).fetchone()
    if n.event == "A01":
        day = n.admitted
        if isinstance(day, datetime):
            try:
                day = day.astimezone(ZoneInfo(cfg.dates.zone)).date()
            except OverflowError:
                day = None

        def dispute(reason):
            # This date is unresolved. Keep both existing and later-arriving discharges
            # on hold, including corrections, until a staff member checks the source.
            c.execute(
                "UPDATE messages SET disputed_admission=%s WHERE facility=%s AND message_id=%s",
                (day, *key),
            )
            affected = c.execute(
                """UPDATE episodes SET state='review',version=version+1
                WHERE patient=%s AND state=ANY(%s) AND discharged<=%s RETURNING id""",
                (p["id"], list(CONTACTABLE), day),
            ).fetchall()
            for episode in affected:
                audit(
                    c,
                    actor,
                    "Admission needs review",
                    episode["id"],
                    message=n.message_id,
                    proposed=str(day),
                )
            return finish("Review required", issue=reason, proposed=str(day))

        if not day or day > today:
            return finish(
                "Review required", issue="Verify admission date or message order"
            )
        if old and old["discharged"] and day > old["discharged"]:
            return dispute("Admission after discharge for the same visit")
        seen = c.execute(
            """INSERT INTO admissions VALUES (%s,%s,%s) ON CONFLICT DO NOTHING
                       RETURNING admitted""",
            (p["id"], n.visit, day),
        ).fetchone()
        if not seen:
            prior = c.execute(
                "SELECT admitted FROM admissions WHERE patient=%s AND visit=%s",
                (p["id"], n.visit),
            ).fetchone()
            if prior["admitted"] != day:
                return dispute("Conflicting admission dates")
            return finish("Duplicate admission ignored")
        paused = c.execute(
            """UPDATE episodes SET state='readmitted', version=version+1
            WHERE patient=%s AND visit<>%s AND state=ANY(%s) AND discharged<%s RETURNING id""",
            (p["id"], n.visit, list(ACTIVE), day),
        ).fetchall()
        for row in paused:
            audit(c, actor, "Readmitted", row["id"], message=n.message_id)
        uncertain = c.execute(
            """UPDATE episodes SET state='review',version=version+1
            WHERE patient=%s AND visit<>%s AND state=ANY(%s) AND discharged=%s RETURNING id""",
            (p["id"], n.visit, list(CONTACTABLE), day),
        ).fetchall()
        for row in uncertain:
            audit(c, actor, "Same-day admission needs review", row["id"])
        return finish("Readmission recorded", paused=len(paused))
    if n.event in ("A08", "A13") and not old:
        return finish("Review required", issue="No matching visit for update")
    if n.event == "A13":
        if old["state"] != "cancelled":
            c.execute(
                "UPDATE episodes SET state='cancelled',version=version+1 WHERE id=%s",
                (old["id"],),
            )
        return finish("Cancelled", old["id"], previous=old["state"])
    policy = cfg.snapshot()
    dates = None
    if n.discharged:
        try:
            dates = calculate(
                n.discharged, old["received"] if old else received, today, cfg.dates
            )
        except (ValueError, OverflowError):
            dates = None
    disp = n.disposition.strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,20}", disp):
        disp = "unknown"
    if old and old["state"] in ("cancelled", "deceased"):
        if (
            old["state"] == "cancelled"
            and n.event == "A03"
            and (old["discharged"], old["disposition"])
            != (dates.discharged if dates else None, disp)
        ):
            return finish(
                "Review required", old["id"], issue="Discharge after cancellation"
            )
        return finish("Update suppressed", old["id"])
    if not dates or dates.discharged > today:
        state = "review"
        dates = None
    elif disp in cfg.transfer_codes:
        state = "coordination"
    elif disp != "01":
        state = "review"
    else:
        state = (
            "unreachable"
            if old and old["attempts"] >= cfg.unreachable_after
            else "open"
        )
    if old and n.event == "A03":
        if (old["discharged"], old["disposition"]) == (
            dates.discharged if dates else None,
            disp,
        ):
            return finish("Duplicate visit ignored", old["id"])
        if old["state"] in ACTIVE:
            c.execute(
                "UPDATE episodes SET state='review',version=version+1 WHERE id=%s",
                (old["id"],),
            )
        return finish(
            "Conflicting discharge",
            old["id"],
            issue=None if old["state"] in ACTIVE else "Conflicting discharge",
            previous=str(old["discharged"]),
            proposed=str(dates.discharged if dates else None),
            old_disposition=old["disposition"],
            new_disposition=disp,
        )
    if dates and state in CONTACTABLE:
        prior = c.execute(
            """SELECT max(admitted) AS day FROM admissions WHERE patient=%s AND visit<>%s""",
            (p["id"], n.visit),
        ).fetchone()["day"]
        if prior and prior >= dates.discharged:
            state = "readmitted" if prior > dates.discharged else "review"
    if dates:
        same_visit = c.execute(
            "SELECT admitted FROM admissions WHERE patient=%s AND visit=%s",
            (p["id"], n.visit),
        ).fetchone()
        if same_visit and same_visit["admitted"] > dates.discharged:
            state = "review"
            dates = None
    if (
        dates
        and state in CONTACTABLE
        and c.execute(
            """SELECT 1 FROM messages
        WHERE facility=%s AND mrn=%s AND issue IS NOT NULL AND disputed_admission>=%s""",
            (n.facility, n.mrn, dates.discharged),
        ).fetchone()
    ):
        state = "review"
    # An earlier correction may supersede the original discharge, including its disposition.
    # Preserve the exception until staff submit a verified correction with a new message ID.
    if (
        not old
        and c.execute(
            """SELECT 1 FROM messages WHERE facility=%s AND mrn=%s AND visit=%s
              AND issue IS NOT NULL AND kind='A08'""",
            (n.facility, n.mrn, n.visit),
        ).fetchone()
    ):
        state = "review"
        dates = None
    pending = c.execute(
        """UPDATE messages SET issue=NULL WHERE facility=%s AND mrn=%s AND visit=%s
                       AND issue IS NOT NULL AND kind='A13' RETURNING message_id""",
        (n.facility, n.mrn, n.visit),
    ).fetchall()
    if pending:
        state = "cancelled"
    if old and old["state"] not in ACTIVE:
        state = old["state"]  # a correction must not reopen an inactive visit
    fields = (
        state,
        dates.discharged if dates else None,
        dates.target if dates else None,
        dates.due if dates else None,
        dates.last_working_day if dates else None,
        bool(dates and dates.notice_late and cfg.mark_late),
        Jsonb(policy),
        disp,
    )
    if old:
        eid = old["id"]
        c.execute(
            """UPDATE episodes SET state=%s,discharged=%s,target=%s,due=%s,workday=%s,
                     late=%s,policy=%s,disposition=%s,version=version+1 WHERE id=%s""",
            (*fields, eid),
        )
    else:
        eid = c.execute(
            """INSERT INTO episodes(state,discharged,target,due,workday,late,policy,
                         disposition,patient,visit,received) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                         RETURNING id""",
            (*fields, p["id"], n.visit, received),
        ).fetchone()["id"]
    for msg in pending:
        audit(c, actor, "Matched earlier cancellation", eid, message=msg["message_id"])
    if n.event == "A08":
        c.execute(
            """UPDATE messages SET issue=NULL WHERE facility=%s AND mrn=%s AND visit=%s
                  AND kind='A08' AND issue IS NOT NULL""",
            (n.facility, n.mrn, n.visit),
        )
    previous = (
        {
            k: str(old[k])
            for k in ("discharged", "target", "due", "state", "disposition")
        }
        if old
        else {}
    )
    return finish(
        "Dates corrected" if old else "Discharge received",
        eid,
        previous=previous,
        state=state,
        discharged=str(fields[1]),
        target=str(fields[2]),
        due=str(fields[3]),
        policy=policy,
    )


def act(c, eid, version, action, actor, note=""):
    note = note.strip()
    if len(note) > 300 or "\0" in note:
        raise Invalid("Use a shorter note.")
    p = c.execute(
        """SELECT p.* FROM patients p JOIN episodes e ON e.patient=p.id
                   WHERE e.id=%s FOR UPDATE OF p""",
        (eid,),
    ).fetchone()
    if not p:
        raise Invalid("Visit not found.")
    row = c.execute("SELECT * FROM episodes WHERE id=%s FOR UPDATE", (eid,)).fetchone()
    if row["version"] != version or p["deceased"]:
        raise Invalid("This record changed. Reopen it before logging an action.")
    if action == "deceased":
        if note != "DECEASED":
            raise Invalid("Confirmation is required.")
        c.execute("UPDATE patients SET deceased=true WHERE id=%s", (p["id"],))
        ids = c.execute(
            """UPDATE episodes SET state='deceased',version=version+1 WHERE patient=%s
                         AND state = ANY(%s) RETURNING id""",
            (p["id"], list(ACTIVE) + ["readmitted"]),
        ).fetchall()
        for item in ids:
            audit(c, actor, "Deceased", item["id"])
        c.execute(
            "UPDATE messages SET issue=NULL WHERE facility=%s AND mrn=%s AND issue IS NOT NULL",
            (p["facility"], p["mrn"]),
        )
        audit(c, actor, "All prompts stopped", eid)
        return
    if row["state"] not in ACTIVE:
        raise Invalid("This episode is inactive.")
    attempts = row["attempts"]
    if action == "close":
        if not note:
            raise Invalid("Give a reason for closing.")
        state = "closed"
    elif action in ATTEMPTS and row["state"] in CONTACTABLE:
        attempts += 1
        state = (
            "contacted"
            if action == "contacted"
            else (
                "unreachable"
                if attempts >= row["policy"]["unreachable_after"]
                else "open"
            )
        )
    else:
        raise Invalid("Contact is not available for this status.")
    c.execute(
        "UPDATE episodes SET state=%s,attempts=%s,version=version+1 WHERE id=%s",
        (state, attempts, eid),
    )
    audit(
        c,
        actor,
        action,
        eid,
        previous=row["state"],
        state=state,
        reason=note,
        attempt=attempts,
    )


def resolve_issue(c, facility, message_id, actor, reason):
    reason = reason.strip()
    if not reason or len(reason) > 300 or "\0" in reason:
        raise Invalid("Give a short synthetic reason for resolving the notice.")
    msg = c.execute(
        """SELECT issue,episode,kind FROM messages WHERE facility=%s AND message_id=%s
                     AND issue IS NOT NULL FOR UPDATE""",
        (facility, message_id),
    ).fetchone()
    if not msg:
        raise Invalid("Notice already resolved or unavailable. Refresh the worklist.")
    c.execute(
        "UPDATE messages SET issue=NULL WHERE facility=%s AND message_id=%s",
        (facility, message_id),
    )
    audit(
        c,
        actor,
        "Notice resolved",
        msg["episode"],
        facility=facility,
        message=message_id,
        issue=msg["issue"],
        kind=msg["kind"],
        reason=reason,
    )


def classify(row, now):
    today = now.astimezone(ZoneInfo(row["policy"]["zone"])).date()
    if row["state"] not in CONTACTABLE:
        return row["state"]
    if row["due"] < today:
        return "overdue"
    if row["due"] == today:
        return "due today"
    if row["target"] < today:
        return "priority"
    return "on track"
