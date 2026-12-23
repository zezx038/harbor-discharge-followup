"""Narrow HL7 v2.5 ADT profile for the synthetic discharge follow-up demo.

This is not a general-purpose HL7 parser. The profile is:

* One message of at most 65,536 characters, with CR, CRLF or LF between
  segments and an optional final delimiter. Batches are rejected.
* Standard delimiters (``|^~\\&``), version 2.5, and MSH-11 of D, P or T.
* Exactly one MSH, PID and PV1, in that order. EVN is optional, but if present
  it must directly follow MSH and EVN-1 must equal the MSH-9 event. Other
  segments are ignored.
* Events: A03 discharge, A13 cancelled discharge, A01 readmission, and A08,
  which means a discharge date correction in this demo only.
* MSH-4, MSH-10, PID-3.1 and PV1-19.1 are 1-64 ASCII letters, digits, dots,
  hyphens or underscores. PID-3 and PV1-19 must not repeat, and an assigning
  authority (component 4), when given, must equal MSH-4.
* PV1-44 (admission) and PV1-45 (discharge) use YYYYMMDD or YYYYMMDDHHMMSS+/-ZZZZ. Anything else gives ``None``.
* PV1-36.1 is returned raw. It is untrusted text, and neither it nor any other
  field is used to infer that a patient has died.

Errors are ``ValueError`` with fixed wording that never includes record content.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

__all__ = ["Notice", "generate", "parse"]

_MAX_CHARS = 65_536
_HEADER = "MSH|^~\\&|"
_BATCH_SEGMENTS = {"FHS", "BHS", "BTS", "FTS"}
_STRUCTURES = {
    "A01": "ADT_A01",
    "A03": "ADT_A03",
    "A08": "ADT_A01",
    "A13": "ADT_A01",
}
# Fixed so generated messages are deterministic and clearly synthetic.
_MESSAGE_TIME = "20000101000000+0000"

_SAFE = re.compile(r"[A-Za-z0-9._-]{1,64}")
_SEGMENT_NAME = re.compile(r"[A-Z][A-Z0-9]{2}")
_CONTROL = re.compile(r"[\x00-\x0c\x0e-\x1f\x7f]")
_TIMESTAMP = re.compile(r"([0-9]{8})(?:([0-9]{6})([+-])([0-9]{2})([0-9]{2}))?")


@dataclass(frozen=True)
class Notice:
    """The fields this demo reads from one ADT message."""

    event: str
    message_id: str
    facility: str
    mrn: str
    visit: str
    discharged: date | datetime | None
    disposition: str
    admitted: date | datetime | None = None


def _safe(value: str, label: str) -> str:
    if not isinstance(value, str) or _SAFE.fullmatch(value) is None:
        raise ValueError(f"invalid {label}")
    return value


def _field(parts: list[str], index: int) -> str:
    return parts[index] if index < len(parts) else ""


def _identifier(field: str, facility: str, label: str) -> str:
    if "~" in field:
        raise ValueError(f"repeated {label}")
    components = field.split("^")
    value = _safe(components[0], label)
    if _field(components, 3) not in ("", facility):
        raise ValueError(f"{label} assigning authority mismatch")
    return value


def _timestamp(value: str) -> date | datetime | None:
    match = _TIMESTAMP.fullmatch(value)
    if match is None:
        return None
    day, clock, sign, hours, minutes = match.groups()
    year, month, dom = int(day[:4]), int(day[4:6]), int(day[6:])
    try:
        if clock is None:
            return date(year, month, dom)
        offset = timedelta(hours=int(hours), minutes=int(minutes))
        if int(minutes) > 59 or offset > timedelta(hours=14):
            return None
        return datetime(
            year,
            month,
            dom,
            int(clock[:2]),
            int(clock[2:4]),
            int(clock[4:]),
            tzinfo=timezone(-offset if sign == "-" else offset),
        )
    except ValueError:
        return None


def _segments(raw: str) -> dict[str, list[str]]:
    """Check the message structure and return the split core segments."""
    if not isinstance(raw, str):
        raise ValueError("HL7 message must be text")
    if len(raw) > _MAX_CHARS:
        raise ValueError("HL7 message is too large")
    text = raw.replace("\r\n", "\r").replace("\n", "\r")
    if _CONTROL.search(text):
        raise ValueError("HL7 message contains control characters")
    if text.endswith("\r"):
        text = text[:-1]

    lines = text.split("\r")
    names = [line.split("|", 1)[0] for line in lines]
    if not _BATCH_SEGMENTS.isdisjoint(names):
        raise ValueError("HL7 batches are not supported")
    if not lines[0].startswith(_HEADER):
        raise ValueError("unsupported HL7 header or delimiters")
    if any(_SEGMENT_NAME.fullmatch(name) is None for name in names):
        raise ValueError("malformed HL7 segment")
    if any(names.count(name) != 1 for name in ("MSH", "PID", "PV1")):
        raise ValueError("missing or repeated core HL7 segment")
    if names.count("EVN") > 1:
        raise ValueError("missing or repeated core HL7 segment")
    if names.index("PID") > names.index("PV1") or (
        "EVN" in names and names.index("EVN") != 1
    ):
        raise ValueError("unexpected HL7 segment order")
    return {
        name: line.split("|")
        for name, line in zip(names, lines, strict=True)
        if name in ("MSH", "EVN", "PID", "PV1")
    }


def parse(raw: str) -> Notice:
    """Parse one message in the demo profile, or raise a content-free ValueError."""
    segments = _segments(raw)
    # MSH-1 is the field separator itself, so MSH-n is at index n - 1.
    msh, pid, pv1 = segments["MSH"], segments["PID"], segments["PV1"]

    if _field(msh, 11) != "2.5":
        raise ValueError("unsupported HL7 version")
    if _field(msh, 10) not in ("D", "P", "T"):
        raise ValueError("unsupported HL7 processing ID")

    message_type = _field(msh, 8).split("^")
    if (
        len(message_type) not in (2, 3)
        or message_type[0] != "ADT"
        or message_type[1] not in _STRUCTURES
    ):
        raise ValueError("unsupported HL7 event")
    event = message_type[1]
    if _field(message_type, 2) not in ("", _STRUCTURES[event]):
        raise ValueError("inconsistent HL7 event")
    if "EVN" in segments and _field(segments["EVN"], 1) != event:
        raise ValueError("inconsistent HL7 event")

    message_id = _safe(_field(msh, 9), "message ID")
    facility = _safe(_field(msh, 3), "facility")
    return Notice(
        event=event,
        message_id=message_id,
        facility=facility,
        mrn=_identifier(_field(pid, 3), facility, "MRN"),
        visit=_identifier(_field(pv1, 19), facility, "visit"),
        admitted=_timestamp(_field(pv1, 44)),
        discharged=_timestamp(_field(pv1, 45)),
        disposition=_field(pv1, 36).split("^", 1)[0],
    )


def generate(
    event: str,
    message_id: str,
    facility: str,
    mrn: str,
    visit: str,
    discharged: str = "",
    disposition: str = "01",
    *,
    admitted: str = "",
) -> str:
    """Build a synthetic test message, without names, in the demo profile.

    ``discharged`` is a raw PV1-45 timestamp or blank. ``disposition`` is blank
    or follows the same character rules as the identifiers.
    """
    if not isinstance(event, str) or event not in _STRUCTURES:
        raise ValueError("unsupported HL7 event")
    _safe(message_id, "message ID")
    _safe(facility, "facility")
    _safe(mrn, "MRN")
    _safe(visit, "visit")
    if not isinstance(discharged, str) or (
        discharged != "" and _timestamp(discharged) is None
    ):
        raise ValueError("invalid discharge timestamp")
    if disposition != "":
        _safe(disposition, "disposition")

    pv1 = [""] * 46
    pv1[0:3] = ["PV1", "1", "I"]
    pv1[19] = f"{visit}^^^{facility}^VN"
    pv1[36] = disposition
    if not isinstance(admitted, str) or (admitted and _timestamp(admitted) is None):
        raise ValueError("invalid admission timestamp")
    pv1[44] = admitted
    pv1[45] = discharged
    segments = [
        f"{_HEADER}FOLLOWUP_DEMO|{facility}|||{_MESSAGE_TIME}||"
        f"ADT^{event}^{_STRUCTURES[event]}|{message_id}|T|2.5",
        f"EVN|{event}|{_MESSAGE_TIME}",
        f"PID|1||{mrn}^^^{facility}^MR",
        "|".join(pv1),
    ]
    return "\r".join(segments) + "\r"
