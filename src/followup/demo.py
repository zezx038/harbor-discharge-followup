"""Local setup and reproducible synthetic demo. Run with python -m followup.demo."""

import argparse
from datetime import UTC, datetime, timedelta
from getpass import getpass
from zoneinfo import ZoneInfo

from . import adt, auth, fhir
from .storage import audit, connect, install, practice
from .worklist import act, ingest

BASE = "http://127.0.0.1:58080/fhir"


def import_patients(path):
    rows = list(fhir.patients(path, limit=8))
    if len(rows) < 6:
        raise ValueError(
            "Provide a Synthea archive with at least six distinct living patients."
        )
    for resource in rows:
        patient = fhir.push(BASE, resource)
        key = patient["id"]
        name = patient["name"][0]
        label = name["given"][0] + " " + name["family"]
        with connect() as c:
            added = c.execute(
                """INSERT INTO patients(id,facility,mrn,label) VALUES(%s,'DEMO',%s,%s)
                                 ON CONFLICT (id) DO NOTHING RETURNING id""",
                (key, "S-" + key[5:].upper(), label),
            ).fetchone()
            if added:
                audit(c, "setup", "Synthetic patient added", source=key)
    print(f"Verified {len(rows)} synthetic Patient resources in HAPI FHIR.")


def seed(c):
    people = c.execute("SELECT * FROM patients ORDER BY id LIMIT 8").fetchall()
    if len(people) < 6:
        raise ValueError("Load the Synthea sample first.")
    cfg = practice()
    now = datetime.now(UTC)
    today = now.astimezone(ZoneInfo(cfg.dates.zone)).date()
    for i, p in enumerate(people):
        visit = f"DEMO-{i + 1:03}"
        if c.execute(
            "SELECT 1 FROM episodes WHERE patient=%s AND visit=%s", (p["id"], visit)
        ).fetchone():
            continue
        days = (10, 4, 1, 7, 3, 2, 0, 5)[i]
        stamp = (today - timedelta(days=days)).strftime("%Y%m%d") if i != 4 else ""
        raw = adt.generate(
            "A03", visit, "DEMO", p["mrn"], visit, stamp, "03" if i == 5 else "01"
        )
        eid, _ = ingest(c, raw, "setup", received=now, config=cfg)
        if i in (0, 1):
            act(c, eid, 1, "voicemail", "setup")
        if i == 7:
            act(c, eid, 1, "contacted", "setup")
    print("Sample visits ready.")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    sub.add_parser("seed")
    sub.add_parser("import").add_argument("archive")
    sub.add_parser("user").add_argument("username")
    args = p.parse_args()
    if args.command == "import":
        import_patients(args.archive)
        return
    with connect() as c:
        if args.command == "init":
            install(c)
        elif args.command == "user":
            password = getpass("Local demo password (at least 12 characters): ")
            if password != getpass("Repeat password: "):
                raise ValueError("Passwords do not match.")
            auth.create(c, args.username, password)
        else:
            seed(c)


if __name__ == "__main__":
    main()
