"""Database tests use an isolated temporary schema, never seeded demo records."""

import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from uuid import uuid4

import psycopg
from psycopg import sql

from followup.adt import generate
from followup.storage import connect, install
from followup.worklist import Invalid, act, classify, ingest

NOW = datetime(2027, 1, 14, 12, tzinfo=UTC)


@unittest.skipUnless(
    os.getenv("FOLLOWUP_INTEGRATION") == "1", "requires demo PostgreSQL"
)
class Database(unittest.TestCase):
    def setUp(self):
        self.schema = "test_" + uuid4().hex
        self.db = connect()
        self.addCleanup(self.cleanup)
        self.db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.select(self.db)
        install(self.db)
        self.db.execute("""INSERT INTO patients(id,facility,mrn,label)
                           VALUES('one','DEMO','M1','One Test'),('two','OTHER','M1','Two Test')""")
        self.db.commit()

    def select(self, c):
        c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema)))
        return c

    def cleanup(self):
        self.db.rollback()
        self.db.execute(
            sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                sql.Identifier(self.schema)
            )
        )
        self.db.commit()
        self.db.close()

    def send(
        self,
        event="A03",
        visit="V1",
        stamp="20270104",
        disp="01",
        msg=None,
        facility="DEMO",
        mrn="M1",
        admitted="",
    ):
        raw = generate(
            event,
            msg or uuid4().hex,
            facility,
            mrn,
            visit,
            stamp,
            disp,
            admitted=admitted,
        )
        return ingest(self.db, raw, "staff", received=NOW)[0]

    def get(self, eid):
        return self.db.execute("SELECT * FROM episodes WHERE id=%s", (eid,)).fetchone()

    def action(self, eid, action, note=""):
        act(self.db, eid, self.get(eid)["version"], action, "staff", note)

    def test_late_duplicates_and_correction(self):
        eid = self.send(msg="msg")
        r = self.get(eid)
        self.assertTrue(r["late"])
        self.assertEqual(classify(r, NOW), "overdue")
        self.assertEqual(self.send(msg="msg"), eid)
        self.assertEqual(self.send(), eid)
        self.assertEqual(self.get(eid)["version"], 1)
        with self.assertRaises(Invalid):
            self.send(stamp="20270112", msg="msg")
        self.send("A08", stamp="20270112")
        self.assertFalse(self.get(eid)["late"])
        self.assertEqual(self.get(eid)["due"], date(2027, 1, 19))
        e = self.db.execute(
            "SELECT details FROM history WHERE event='Dates corrected'"
        ).fetchone()["details"]
        self.assertEqual(e["previous"]["due"], "2027-01-11")
        self.assertEqual(e["due"], "2027-01-19")
        self.assertEqual(e["policy"]["source_checked"], "2026-12-23")

    def test_contact_and_staff_closure(self):
        i = self.send()
        self.action(i, "voicemail")
        self.assertEqual(self.get(i)["state"], "open")
        with self.assertRaises(Invalid):
            act(self.db, i, 1, "no_answer", "staff")
        self.action(i, "no_answer")
        self.assertEqual(self.get(i)["state"], "unreachable")
        with self.assertRaises(Invalid):
            self.action(i, "close", " ")
        self.action(i, "close", "Verified synthetic outcome")
        self.assertEqual(self.get(i)["state"], "closed")
        self.send("A08", stamp="20270107")
        self.assertEqual(self.get(i)["state"], "closed")

    def test_admission_order(self):
        a = self.send()
        self.send("A01", visit="V2", stamp="", admitted="20270107")
        self.assertEqual(self.get(a)["state"], "readmitted")
        with self.assertRaises(Invalid):
            self.action(a, "contacted")
        b = self.send(visit="V2", stamp="20270110")
        self.assertEqual(self.get(b)["due"], date(2027, 1, 17))
        self.send("A01", visit="V2", stamp="", admitted="20270107")
        self.assertEqual(self.get(b)["state"], "open")
        self.send("A01", visit="V3", stamp="")
        self.assertEqual(self.get(b)["state"], "open")
        self.action(b, "contacted")
        self.assertEqual(self.get(b)["state"], "contacted")

    def test_conflicts_and_cancellation(self):
        i = self.send()
        self.send(disp="03")
        self.assertEqual(self.get(i)["state"], "review")
        self.send("A13", stamp="")
        self.assertEqual(self.get(i)["state"], "cancelled")
        self.send("A13", visit="V2", stamp="")
        second = self.send(visit="V2")
        self.assertEqual(self.get(second)["state"], "cancelled")
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) AS n FROM messages WHERE issue IS NOT NULL"
            ).fetchone()["n"],
            0,
        )

    def test_manual_review_no_false_match(self):
        self.assertIsNone(self.send(mrn="missing"))
        i = self.send(stamp="")
        self.assertEqual(self.get(i)["state"], "review")
        self.assertIsNone(self.get(i)["due"])
        with self.assertRaises(Invalid):
            self.action(i, "contacted")
        self.send("A08")
        self.assertEqual(self.get(i)["state"], "open")
        other = self.send(facility="OTHER")
        self.assertNotEqual(self.get(i)["patient"], self.get(other)["patient"])
        k = self.send(visit="V2", disp="03")
        self.assertEqual(self.get(k)["state"], "coordination")
        with self.assertRaises(Invalid):
            self.action(k, "voicemail")
        self.send("A08", visit="V3")
        self.action(i, "deceased", "DECEASED")
        self.assertEqual(self.get(k)["state"], "deceased")
        self.assertEqual(self.get(i)["state"], "deceased")
        self.assertEqual(self.get(other)["state"], "open")
        self.assertIsNone(self.send(visit="V4"))
        self.assertFalse(
            self.db.execute(
                "SELECT * FROM messages WHERE mrn='M1' AND issue IS NOT NULL"
            ).fetchall()
        )

    def test_only_synthetic_messages_and_bounded_input(self):
        raw = generate("A03", "K", "DEMO", "M1", "V1", "20270101")
        for invalid in (raw.replace("|T|", "|P|"), raw + "x" * 65536, "not an ADT"):
            with self.assertRaises(Invalid):
                ingest(self.db, invalid, "test")
        self.assertFalse(self.db.execute("SELECT * FROM messages").fetchall())

    def test_concurrent_duplicate(self):
        barrier = threading.Barrier(2)

        def send(_):
            with connect() as c:
                self.select(c)
                barrier.wait(timeout=10)
                return ingest(
                    c,
                    generate("A03", "K", "DEMO", "M1", "V1", "20270101"),
                    "test",
                    received=NOW,
                )[0]

        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = list(pool.map(send, range(2)))
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(
            self.db.execute("SELECT count(*) AS n FROM episodes").fetchone()["n"], 1
        )

    def test_audit_immutable(self):
        self.send()
        with self.assertRaises(psycopg.Error):
            self.db.execute("DELETE FROM history")

    def test_late_admission_pauses_only_previous_visits(self):
        first = self.send()
        last = self.send(visit="V2", stamp="20270110")
        self.send("A01", visit="V2", stamp="", admitted="20270107")
        self.assertEqual(self.get(first)["state"], "readmitted")
        self.assertEqual(self.get(last)["state"], "open")
        self.assertIsNone(
            self.db.execute("SELECT * FROM messages WHERE issue IS NOT NULL").fetchone()
        )
        self.send("A01", visit="V2", stamp="", admitted="20270111")
        self.assertEqual(self.get(last)["state"], "review")
        self.assertIsNotNone(
            self.db.execute("SELECT * FROM messages WHERE issue IS NOT NULL").fetchone()
        )

    def test_early_correction_requires_verified_replacement(self):
        self.send("A08", disp="03")
        first = self.send()
        self.assertEqual(self.get(first)["state"], "review")
        self.assertIsNone(self.get(first)["due"])
        with self.assertRaises(Invalid):
            self.action(first, "contacted")
        self.send("A08", disp="03")
        self.assertEqual(self.get(first)["state"], "coordination")
        self.assertIsNone(
            self.db.execute("SELECT * FROM messages WHERE issue IS NOT NULL").fetchone()
        )
        self.send("A08", visit="V2", disp="03")
        self.send("A13", visit="V2")
        self.assertEqual(self.get(self.send(visit="V2"))["state"], "cancelled")

    def test_changed_discharge_after_cancellation_requires_review(self):
        eid = self.send()
        self.send("A13")
        self.send()
        self.assertIsNone(
            self.db.execute("SELECT * FROM messages WHERE issue IS NOT NULL").fetchone()
        )
        self.send(stamp="20270109")
        self.assertEqual(self.get(eid)["state"], "cancelled")
        self.assertEqual(
            self.db.execute(
                "SELECT * FROM messages WHERE issue IS NOT NULL"
            ).fetchone()["issue"],
            "Discharge after cancellation",
        )

    def test_discharge_before_admission_not_callable(self):
        self.send("A01", stamp="", admitted="20270109")
        eid = self.send()
        self.assertEqual(self.get(eid)["state"], "review")
        self.assertIsNone(self.get(eid)["due"])
        self.send("A08", stamp="20270111")
        self.assertEqual(self.get(eid)["state"], "open")

    def test_same_day_and_out_of_order_admission(self):
        self.send("A01", visit="V2", stamp="", admitted="20270110")
        first = self.send()
        same_day = self.send(visit="V3", stamp="20270110")
        self.assertEqual(self.get(first)["state"], "readmitted")
        self.assertEqual(self.get(same_day)["state"], "review")
        with self.assertRaises(Invalid):
            self.action(same_day, "voicemail")

    def test_admission_conflict_holds_existing_and_later_messages(self):
        from followup.worklist import resolve_issue

        first = self.send(stamp="20270110")
        self.send("A01", visit="V2", stamp="", admitted="20270109")
        self.assertEqual(self.get(first)["state"], "open")
        self.send("A01", visit="V2", stamp="", admitted="20270112", msg="changed")
        self.assertEqual(self.get(first)["state"], "review")
        with self.assertRaises(Invalid):
            self.action(first, "voicemail")
        self.send("A08", stamp="20270110")
        self.assertEqual(self.get(first)["state"], "review")
        other = self.send(visit="V3", stamp="20270111")
        self.assertEqual(self.get(other)["state"], "review")
        resolve_issue(self.db, "DEMO", "changed", "staff", "Wrong visit ID verified")
        self.assertEqual(self.get(first)["state"], "review")
        self.send("A08", stamp="20270110")
        self.assertEqual(self.get(first)["state"], "open")

    def test_postdated_admission_blocks_other_earlier_visit(self):
        first = self.send(stamp="20270110")
        self.send(visit="V2", stamp="20270111")
        self.send("A01", visit="V2", stamp="", admitted="20270112")
        self.assertEqual(self.get(first)["state"], "review")
        with self.assertRaises(Invalid):
            self.action(first, "contacted")

    def test_changed_inactive_discharge_is_visible(self):
        for visit, action, state in (
            ("V1", "contacted", "contacted"),
            ("V2", "close", "closed"),
        ):
            eid = self.send(visit=visit)
            self.action(eid, action, "Verified")
            self.send(visit=visit, stamp="20270112")
            self.assertEqual(self.get(eid)["state"], state)
            notice = self.db.execute(
                "SELECT issue FROM messages WHERE episode=%s AND issue IS NOT NULL",
                (eid,),
            ).fetchone()
            self.assertEqual(notice["issue"], "Conflicting discharge")
