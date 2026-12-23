import gzip
import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import httpx

from followup import fhir

SYNTHEA = "https://github.com/synthetichealth/synthea"
BASE = "http://127.0.0.1:8080/fhir"


def source(source_id="src-1", **changes):
    """Build a Synthea-like Patient; a change of None removes the field."""
    official = {"use": "official", "family": "Abernathy", "given": ["Ada", "May"]}
    patient = {
        "resourceType": "Patient",
        "id": source_id,
        "text": {"div": "note"},
        "identifier": [
            {"system": SYNTHEA, "value": source_id},
            {"system": "urn:ssn", "value": "999-00-0000"},
        ],
        "name": [
            {"use": "maiden", "family": "Oldname", "given": ["Ada"]},
            {**official, "prefix": ["Ms."]},
        ],
        "telecom": [{"value": "555-0100"}],
        "address": [{"city": "Boston"}],
        "birthDate": "1970-02-03",
        **changes,
    }
    return {name: value for name, value in patient.items() if value is not None}


def projected(source_id="src-1"):
    key = "demo-" + hashlib.sha256(source_id.encode()).hexdigest()[:16]
    return {
        "resourceType": "Patient",
        "id": key,
        "identifier": [{"system": "urn:followup:demo", "value": key}],
        "name": [{"family": "Abernathy", "given": ["Ada", "May"]}],
        "birthDate": "1970-02-03",
    }


def bundle(*resources):
    entries = [{"resource": resource} for resource in resources]
    return {"resourceType": "Bundle", "type": "transaction", "entry": entries}


class PatientsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "sample.zip"

    def write(self, members):
        with zipfile.ZipFile(self.path, "w") as archive:
            for name, content in members.items():
                if not isinstance(content, bytes):
                    content = json.dumps(content).encode()
                archive.writestr(name, content)

    def read(self, *resources, **options):
        self.write({"fhir/a.json": bundle(*resources)})
        return list(fhir.patients(self.path, **options))

    def assert_rejected(self, text, **options):
        with self.assertRaises(ValueError) as caught:
            list(fhir.patients(self.path, **options))
        self.assertIn(text, str(caught.exception))
        self.assertNotIn("Abernathy", str(caught.exception))
        self.assertIsNone(caught.exception.__context__)

    def test_projects_only_minimal_patient_fields(self):
        condition = {"resourceType": "Condition", "id": "c1"}
        self.assertEqual(self.read(condition, source()), [projected()])
        self.assertEqual(self.read(source(deceasedBoolean=False)), [projected()])

    def test_skips_hospital_and_other_files(self):
        self.write(
            {
                "fhir/hospitalInformation1.json": bundle(source("h")),
                "fhir/practitionerInformation1.json": bundle(source("p")),
                "fhir/readme.txt": b"hello",
                "fhir/z.json": bundle(source()),
            }
        )
        self.assertEqual(list(fhir.patients(self.path)), [projected()])

    def test_skips_unselectable_patients(self):
        one, two = ({"system": SYNTHEA, "value": value} for value in "12")
        for changes in (
            {"deceasedDateTime": "2001-01-01T00:00:00Z"},
            {"deceasedBoolean": True},
            {"identifier": None},
            {"identifier": [{"system": "urn:x", "value": "1"}]},
            {"identifier": [{"system": SYNTHEA, "value": ""}]},
            {"identifier": [one, two]},
            {"name": None},
            {"name": [{"family": "", "given": ["Ada"]}]},
            {"name": [{"family": "Abernathy", "given": []}]},
            {"birthDate": None},
            {"birthDate": "1970"},
            {"birthDate": "19700203"},
            {"birthDate": "1970-02-31"},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.read(source(**changes)), [])

    def test_duplicates_do_not_use_up_the_limit(self):
        self.write(
            {
                "a.json": bundle(source("one"), source("one")),
                "b.json": bundle(source("one"), source("two")),
            }
        )
        result = list(fhir.patients(self.path, limit=2))
        self.assertEqual(result, [projected("one"), projected("two")])

    def test_limit(self):
        many = [source(f"src-{number}") for number in range(8)]
        self.assertEqual(len(self.read(*many)), 6)
        self.assertEqual(len(self.read(*many, limit=2)), 2)
        for limit in (0, -1, 101, True, "3", None):
            with self.subTest(limit=limit):
                self.assert_rejected("limit must be", limit=limit)

    def test_size_caps(self):
        self.write({"a.json": bundle(source())})
        for name in ("_MAX_ARCHIVE", "_MAX_MEMBER", "_MAX_TOTAL"):
            with self.subTest(name), mock.patch.object(fhir, name, 0):
                self.assert_rejected("size limit")

    def test_deflated_and_cumulative_boundary(self):
        first = json.dumps(bundle(source("first"))).encode()
        second = json.dumps(bundle(source("second"))).encode()
        with zipfile.ZipFile(
            self.path, "w", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            archive.writestr("a.json", first)
            archive.writestr("b.json", second)
        with mock.patch.object(fhir, "_MAX_TOTAL", len(first) + len(second)):
            self.assertEqual(len(list(fhir.patients(self.path))), 2)
        with mock.patch.object(fhir, "_MAX_TOTAL", len(first) + len(second) - 1):
            self.assert_rejected("size limit")

    def test_member_limit_applies_before_the_directory_is_parsed(self):
        self.write({f"{number}.txt": b"" for number in range(3)})
        for chunk in (1, 7, fhir._CHUNK):
            with self.subTest(chunk=chunk), mock.patch.object(fhir, "_CHUNK", chunk):
                with mock.patch.object(fhir, "_MAX_MEMBERS", 3):
                    self.assertEqual(list(fhir.patients(self.path)), [])
                with (
                    mock.patch.object(fhir, "_MAX_MEMBERS", 2),
                    mock.patch.object(fhir.zipfile, "ZipFile") as opened,
                ):
                    self.assert_rejected("too many members")
                opened.assert_not_called()

    def test_missing_malformed_or_corrupt_archive(self):
        self.assert_rejected("cannot be opened")
        self.path.write_bytes(b"not a zip")
        self.assert_rejected("cannot be opened")
        self.write({"a.json": bundle(source())})
        raw = self.path.read_bytes()
        self.path.write_bytes(raw.replace(b"Abernathy", b"Abernathx"))
        self.assert_rejected("cannot be read")

    def test_malformed_members(self):
        for content, text in (
            (b'{"family": "Abernathy"', "valid JSON"),
            (b"[]", "valid JSON"),
            (source(), "transaction Bundle"),
            ({**bundle(), "type": "searchset"}, "transaction Bundle"),
            ({**bundle(), "entry": None}, "transaction Bundle"),
        ):
            with self.subTest(content=content):
                self.write({"Ada_Abernathy.json": content})
                self.assert_rejected(text)


class Server:
    """In-memory FHIR server; ``override`` replaces individual replies."""

    def __init__(self):
        self.store = {}
        self.calls = []
        self.override = {}

    def __call__(self, request):
        path = request.url.path
        kind = "metadata" if path == "/fhir/metadata" else request.method
        self.calls.append(kind)
        reply = self.override.get(kind)
        if isinstance(reply, Exception):
            raise reply
        if reply is not None:
            return reply
        if kind == "metadata":
            body = {"resourceType": "CapabilityStatement", "fhirVersion": "4.0.1"}
            return httpx.Response(200, json=body)
        if kind == "PUT":
            status = 200 if path in self.store else 201
            self.store[path] = json.loads(request.content)
            return httpx.Response(status)
        if path not in self.store:
            return httpx.Response(404, text="unknown Abernathy")
        extra = {"meta": {"versionId": "1"}, "text": {"status": "generated"}}
        return httpx.Response(200, json={**self.store[path], **extra})


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        transport = httpx.MockTransport(self.server)
        patcher = mock.patch.object(fhir, "_TRANSPORT", transport)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.patient = projected()
        self.key = self.patient["id"]

    def assert_fails(self, text, action):
        with self.assertRaises(RuntimeError) as caught:
            action()
        self.assertIn(text, str(caught.exception))
        self.assertNotIn("Abernathy", str(caught.exception))
        self.assertIsNone(caught.exception.__context__)

    def push(self):
        return fhir.push(BASE, self.patient)

    def fetch(self):
        return fhir.fetch(BASE, self.key)

    def test_push_is_repeatable_and_fetch_returns_projection(self):
        self.assertEqual(self.push(), projected())
        self.assertEqual(self.push(), projected())
        self.assertEqual(self.server.calls, ["metadata", "PUT", "GET"] * 2)
        self.assertEqual(self.server.store, {f"/fhir/Patient/{self.key}": projected()})
        self.assertEqual(self.fetch(), projected())
        self.assertEqual(self.patient, projected())

    def test_client_ignores_environment_and_redirects(self):
        with mock.patch.object(fhir.httpx, "Client", wraps=httpx.Client) as client:
            self.push()
        options = client.call_args.kwargs
        self.assertIs(options["trust_env"], False)
        self.assertIs(options["follow_redirects"], False)
        self.assertNotIn(None, options["timeout"].as_dict().values())

    def test_rejects_other_base_urls_without_a_request(self):
        for base in (
            "https://127.0.0.1:8080/fhir",
            "http://localhost:8080/fhir",
            "http://127.0.0.1/fhir",
            "http://127.0.0.1:0/fhir",
            "http://127.0.0.1:65536/fhir",
            BASE + "/",
            BASE + "?x=1",
            BASE + "\n",
            "http://user@127.0.0.1:8080/fhir",
            "http://127.0.0.1:8080@example.com/fhir",
            None,
        ):
            with self.subTest(base=base):
                with self.assertRaises(ValueError):
                    fhir.push(base, self.patient)
                with self.assertRaises(ValueError):
                    fhir.fetch(base, self.key)
        self.assertEqual(self.server.calls, [])

    def test_rejects_invalid_patients_and_keys_without_a_request(self):
        for patient in (
            None,
            {},
            source(),
            {**self.patient, "telecom": []},
            {**self.patient, "id": "demo-1"},
            {**self.patient, "id": projected("other")["id"]},
            {**self.patient, "birthDate": "1970"},
            {**self.patient, "name": [{"family": "Abernathy", "given": "Ada"}]},
        ):
            with self.subTest(patient=patient):
                with self.assertRaises(ValueError) as caught:
                    fhir.push(BASE, patient)
                self.assertNotIn("Abernathy", str(caught.exception))
        for key in ("src-1", "demo-", "demo-" + "A" * 16, self.key + "/../x", None):
            with self.subTest(key=key), self.assertRaises(ValueError):
                fhir.fetch(BASE, key)
        self.assertEqual(self.server.calls, [])

    def test_push_requires_r4_metadata(self):
        statement = {"resourceType": "CapabilityStatement"}
        for body, text in (
            ({**statement, "fhirVersion": "5.0.0"}, "R4"),
            ({**statement, "fhirVersion": "4.3.0"}, "R4"),
            (statement, "R4"),
            ({"resourceType": "Patient"}, "CapabilityStatement"),
            ([], "CapabilityStatement"),
        ):
            with self.subTest(body=body):
                self.server.override["metadata"] = httpx.Response(200, json=body)
                self.assert_fails(text, self.push)
        self.assertNotIn("PUT", self.server.calls)

    def test_redirect_is_not_followed(self):
        self.server.override["metadata"] = httpx.Response(
            302, headers={"location": "http://example.com/"}
        )
        self.assert_fails("redirected", self.push)
        self.assertEqual(self.server.calls, ["metadata"])

    def test_transport_failures(self):
        for error, text in (
            (httpx.ReadTimeout("Abernathy"), "timed out"),
            (httpx.ConnectError("Abernathy"), "failed"),
        ):
            for kind in ("metadata", "PUT", "GET"):
                with self.subTest(text=text, kind=kind):
                    self.server.override = {kind: error}
                    self.assert_fails(text, self.push)

    def test_http_errors_do_not_echo_the_body(self):
        self.assert_fails("HTTP 404", self.fetch)
        self.server.override["PUT"] = httpx.Response(422, text="bad Abernathy")
        self.assert_fails("HTTP 422", self.push)

    def test_response_limits(self):
        self.push()
        with mock.patch.object(fhir, "_MAX_RESOURCE", 10):
            self.assert_fails("size limit", self.fetch)
        with mock.patch.object(fhir, "_DEADLINE", -1):
            self.assert_fails("too long", self.fetch)
        self.server.override["GET"] = httpx.Response(
            200, headers={"content-encoding": "gzip"}, content=gzip.compress(b"{}")
        )
        self.assert_fails("encoding", self.fetch)
        self.server.override["GET"] = httpx.Response(200, content=b"Abernathy")
        self.assert_fails("JSON", self.fetch)

    def test_rejects_changed_or_foreign_patients(self):
        other = projected("other")
        own = self.patient["identifier"]
        foreign = "other than the demo Patient"
        for body, text, action in (
            ({"name": [{"family": "Other", "given": ["Ada"]}]}, "not match", self.push),
            ({"birthDate": "1970-02-04"}, "not match", self.push),
            (other, foreign, self.fetch),
            (source(), foreign, self.fetch),
            ({"resourceType": "Person"}, foreign, self.fetch),
            ({"identifier": other["identifier"]}, foreign, self.fetch),
            ({"identifier": own + other["identifier"]}, foreign, self.fetch),
            ({"name": []}, foreign, self.fetch),
            ({"birthDate": "unknown"}, foreign, self.fetch),
            ({"deceasedBoolean": True}, foreign, self.fetch),
        ):
            with self.subTest(body=body):
                reply = httpx.Response(200, json={**self.patient, **body})
                self.server.override["GET"] = reply
                self.assert_fails(text, action)


if __name__ == "__main__":
    unittest.main()
