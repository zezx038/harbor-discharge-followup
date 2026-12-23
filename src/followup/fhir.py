"""Narrow offline adapter for synthetic FHIR R4 Patient resources.

Demonstration data only: Patients come from the public Synthea FHIR sample ZIP
and are exchanged with a FHIR server on this machine's loopback address. Only a
demo id, one synthetic identifier, one name and the birth date are handled.
Conditions, encounters, contact details, notes, references and all other
records are deliberately not imported.

Bad arguments and archives raise ValueError; server and verification problems
raise RuntimeError. Messages never contain record contents.
"""

import hashlib
import json
import os
import re
import time
import zipfile
import zlib
from collections.abc import Iterator
from datetime import date

import httpx

__all__ = ["patients", "push", "fetch"]

_SYNTHEA = "https://github.com/synthetichealth/synthea"
_DEMO = "urn:followup:demo"
_SKIPPED = (".", "hospital", "practitioner")
_ENTRY_MARK = b"PK\x01\x02"  # starts every ZIP central directory entry

_MIB = 1024 * 1024
_CHUNK = _MIB
_MAX_LIMIT = 100
_MAX_ARCHIVE = 256 * _MIB
_MAX_MEMBERS = 20_000
_MAX_MEMBER = 64 * _MIB
_MAX_TOTAL = 512 * _MIB
_MAX_METADATA = 16 * _MIB
_MAX_RESOURCE = _MIB

_TIMEOUT = httpx.Timeout(20.0, connect=5.0)
_DEADLINE = 60.0  # seconds allowed for receiving one response body
_TRANSPORT = None  # replaced by tests; None selects the normal transport


def patients(path, limit: int = 6) -> Iterator[dict]:
    """Yield up to ``limit`` distinct living Patients from a Synthea ZIP.

    Members are read in name order, in memory. Incomplete, deceased and
    duplicate patients are skipped. Errors are raised during iteration.
    """
    if type(limit) is not int or not 1 <= limit <= _MAX_LIMIT:
        raise ValueError(f"limit must be an integer from 1 to {_MAX_LIMIT}")
    seen = set()
    total = 0
    with _open_archive(path) as archive:
        for info in sorted(archive.infolist(), key=lambda item: item.filename):
            name = info.filename.rsplit("/", 1)[-1].lower()
            if not name.endswith(".json") or name.startswith(_SKIPPED):
                continue
            total += info.file_size
            if info.file_size > _MAX_MEMBER or total > _MAX_TOTAL:
                raise ValueError("Synthea archive contents exceed the size limit")
            for resource in _bundle_resources(_read_member(archive, info)):
                patient = _project(resource)
                if patient is None or patient["id"] in seen:
                    continue
                seen.add(patient["id"])
                yield patient
                if len(seen) == limit:
                    return


def push(base: str, patient: dict) -> dict:
    """Store a projected demo Patient on a local R4 server and verify it.

    The id is derived from the source, so repeated pushes update one record.
    """
    _check_base(base)
    wanted = _checked(patient)
    if wanted is None:
        raise ValueError("patient is not a valid projected demo Patient")
    url = f"{base}/Patient/{wanted['id']}"
    with _client() as client:
        _require_r4(client, base)
        _exchange(client, "PUT", url, "Patient update", _MAX_RESOURCE, wanted)
        stored = _read_patient(client, base, wanted["id"])
    if stored != wanted:
        raise RuntimeError("stored Patient does not match the Patient sent")
    return stored


def fetch(base: str, key: str) -> dict:
    """Return the validated demo Patient with id ``key`` from a local server."""
    _check_base(base)
    if not _is_key(key):
        raise ValueError("key must be 'demo-' plus 16 lowercase hex characters")
    with _client() as client:
        return _read_patient(client, base, key)


# Errors below are raised outside except blocks so that chained exceptions
# cannot carry member names or record text.


def _open_archive(path) -> zipfile.ZipFile:
    problem = "cannot be opened as a ZIP file"
    try:
        if os.path.isfile(path):
            if os.path.getsize(path) > _MAX_ARCHIVE:
                problem = "exceeds the size limit"
            elif _has_too_many_members(path):
                problem = "has too many members"
            else:
                return zipfile.ZipFile(path)
    except (OSError, TypeError, ValueError, NotImplementedError, zipfile.BadZipFile):
        pass
    raise ValueError(f"Synthea archive {problem}")


def _has_too_many_members(path) -> bool:
    """Check the entry count before ZipFile builds an object per entry.

    Counting entry markers in the raw file cannot undercount, whatever totals
    the archive declares.
    """
    count, tail = 0, b""
    with open(path, "rb") as file:
        while chunk := file.read(_CHUNK):
            data = tail + chunk
            count += data.count(_ENTRY_MARK)
            if count > _MAX_MEMBERS:
                return True
            tail = data[-3:]  # a marker may span two chunks
    return False


def _read_member(archive, info) -> bytes:
    raw = None
    if info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        try:
            with archive.open(info) as stream:
                raw = stream.read(info.file_size + 1)
        except (OSError, EOFError, RuntimeError, zipfile.BadZipFile, zlib.error):
            pass
    if raw is None or len(raw) != info.file_size:
        raise ValueError("a Synthea archive member cannot be read")
    return raw


def _bundle_resources(raw: bytes) -> list[dict]:
    bundle = _parse_object(raw)
    if bundle is None:
        raise ValueError("a Synthea archive member is not a valid JSON object")
    if (
        bundle.get("resourceType") != "Bundle"
        or bundle.get("type") != "transaction"
        or not isinstance(bundle.get("entry"), list)
    ):
        raise ValueError("a Synthea archive member is not a transaction Bundle")
    return _dicts([entry.get("resource") for entry in _dicts(bundle["entry"])])


def _parse_object(raw: bytes) -> dict | None:
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _dicts(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _project(resource: dict) -> dict | None:
    """Return the minimal demo Patient, or None if it is not selectable."""
    if (
        resource.get("resourceType") != "Patient"
        or "deceasedDateTime" in resource
        or resource.get("deceasedBoolean", False) is not False
    ):
        return None
    sources = [
        item.get("value")
        for item in _dicts(resource.get("identifier"))
        if item.get("system") == _SYNTHEA
    ]
    if not sources or not _is_text(sources[0]):
        return None
    if sources.count(sources[0]) != len(sources):
        return None
    key = "demo-" + hashlib.sha256(sources[0].encode("utf-8")).hexdigest()[:16]
    names = [
        name
        for name in _dicts(resource.get("name"))
        if name.get("use") in (None, "official", "usual")
    ]
    names.sort(key=lambda name: name.get("use") != "official")
    for name in names:
        patient = _checked(
            _demo(key, name.get("family"), name.get("given"), resource.get("birthDate"))
        )
        if patient is not None:
            return patient
    return None


def _demo(key, family, given, birth_date) -> dict:
    return {
        "resourceType": "Patient",
        "id": key,
        "identifier": [{"system": _DEMO, "value": key}],
        "name": [{"family": family, "given": given}],
        "birthDate": birth_date,
    }


def _checked(patient) -> dict | None:
    """Return a fresh copy of an exact demo projection, or None if invalid."""
    try:
        key, birth_date = patient["id"], patient["birthDate"]
        [name] = patient["name"]
        family, given = name["family"], name["given"]
    except (KeyError, TypeError, ValueError):
        return None
    if (
        not _is_key(key)
        or not _is_date(birth_date)
        or not _is_text(family)
        or not isinstance(given, list)
        or not 1 <= len(given) <= 10
        or not all(_is_text(part) for part in given)
    ):
        return None
    clean = _demo(key, family, list(given), birth_date)
    return clean if patient == clean else None  # rejects any other field


def _is_key(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch("demo-[0-9a-f]{16}", value))


def _is_text(value) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 200
        and value == value.strip()
        and value.isprintable()
    )


def _is_date(value) -> bool:
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _check_base(base) -> None:
    match = None
    if isinstance(base, str):
        match = re.fullmatch("http://127[.]0[.]0[.]1:([1-9][0-9]{0,4})/fhir", base)
    if match is None or int(match[1]) > 65535:
        raise ValueError("base must be exactly http://127.0.0.1:<port>/fhir")


def _client() -> httpx.Client:
    return httpx.Client(
        transport=_TRANSPORT,
        trust_env=False,  # ignore proxy settings and .netrc
        follow_redirects=False,
        timeout=_TIMEOUT,
        headers={"Accept": "application/fhir+json", "Accept-Encoding": "identity"},
    )


def _exchange(client, method, url, what, cap, body=None) -> bytes:
    """Send one request and return its size-capped body."""
    content = headers = None
    statuses = (200,)
    if body is not None:
        content = json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/fhir+json"}
        statuses = (200, 201)
    raw = bytearray()
    problem = ""
    deadline = time.monotonic() + _DEADLINE
    try:
        with client.stream(method, url, content=content, headers=headers) as response:
            encoding = response.headers.get("content-encoding", "identity")
            if 300 <= response.status_code < 400:
                problem = "was redirected, which is not allowed"
            elif response.status_code not in statuses:
                problem = f"returned HTTP {response.status_code}"
            elif encoding.lower() != "identity":
                problem = "used an unsupported content encoding"
            else:
                for chunk in response.iter_bytes():
                    raw += chunk
                    if len(raw) > cap:
                        problem = "response exceeds the size limit"
                        break
                    if time.monotonic() > deadline:
                        problem = "response took too long"
                        break
    except httpx.TimeoutException:
        problem = "timed out"
    except (httpx.HTTPError, httpx.StreamError):
        problem = "failed; check that the local server is running"
    if problem:
        raise RuntimeError(f"FHIR {what} {problem}")
    return bytes(raw)


def _require_r4(client, base) -> None:
    url = f"{base}/metadata"
    raw = _exchange(client, "GET", url, "metadata request", _MAX_METADATA)
    statement = _parse_object(raw)
    if statement is None or statement.get("resourceType") != "CapabilityStatement":
        raise RuntimeError("FHIR metadata is not a CapabilityStatement")
    if statement.get("fhirVersion") not in ("4.0.0", "4.0.1"):
        raise RuntimeError("FHIR server does not report FHIR R4")


def _read_patient(client, base, key) -> dict:
    url = f"{base}/Patient/{key}"
    resource = _parse_object(
        _exchange(client, "GET", url, "Patient read", _MAX_RESOURCE)
    )
    if resource is None:
        raise RuntimeError("FHIR Patient read did not return a JSON object")
    # Servers may add meta and a narrative; any other extra field is rejected.
    resource.pop("meta", None)
    resource.pop("text", None)
    patient = _checked(resource)
    if patient is None or patient["id"] != key:
        raise RuntimeError("FHIR server returned something other than the demo Patient")
    return patient
