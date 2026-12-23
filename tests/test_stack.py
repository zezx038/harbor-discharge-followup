"""Read-only check of the locally imported synthetic FHIR demo."""

import os
import unittest

from followup import fhir
from followup.demo import BASE
from followup.storage import connect


@unittest.skipUnless(os.getenv("FOLLOWUP_STACK") == "1", "requires seeded HAPI demo")
class Stack(unittest.TestCase):
    def test_patient_mapping_is_persistent(self):
        with connect() as c:
            rows = c.execute(
                "SELECT id,facility,mrn,label FROM patients ORDER BY id"
            ).fetchall()
            visits = c.execute("SELECT count(*) AS n FROM episodes").fetchone()["n"]
        self.assertGreaterEqual(len(rows), 6)
        self.assertGreaterEqual(visits, 6)
        for row in rows:
            patient = fhir.fetch(BASE, row["id"])
            self.assertEqual(row["facility"], "DEMO")
            self.assertEqual(row["mrn"], "S-" + patient["id"][5:].upper())
            self.assertEqual(
                row["label"],
                patient["name"][0]["given"][0] + " " + patient["name"][0]["family"],
            )
