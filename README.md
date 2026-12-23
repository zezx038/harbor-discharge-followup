# Harbor · discharge follow-up

A hospital sends the same discharge twice. A cancellation arrives before the original notice. A corrected date changes the deadline. What should the person managing the call list see?

Harbor is a local worklist for exploring those questions with synthetic data. It matches test HL7 v2.5 messages to synthetic FHIR R4 patients, tracks staff actions and records how each deadline was calculated.

**Synthetic demonstration only. Never enter patient information. Do not use this software for clinical care, outreach or billing.**

![Harbor worklist with seven active synthetic visits, dates and contact attempts](docs/worklist.png)

## Try the smallest example

**For workflow reviewers** · Download the [three-case walkthrough](docs/workflow-check.html) using GitHub’s download button and open it in a browser. The file runs offline. Each example lets you compare your process with Harbor’s behavior before you install anything.

**For developers** · From an Ubuntu or macOS shell with Python 3.12+ and system time zone data, run the 57 message and calendar tests. These tests use only the Python standard library.

```bash
git clone https://github.com/zezx038/harbor-discharge-followup.git
cd harbor-discharge-followup
PYTHONPATH=src:tests python3 -S -m unittest -q test_adt test_deadlines
```

Read the [14 acceptance cases](docs/specs/release1.md), [ADT parser and generator](src/followup/adt.py), [calendar rules](src/followup/deadlines.py) and [database workflow tests](tests/test_worklist.py). The full demo uses FastAPI, PostgreSQL and HAPI FHIR.

### What the demo does today

| Incoming event | Worklist behavior |
|---|---|
| Identical discharge delivered again | Keeps one visit and the original dates |
| Cancellation delivered before discharge | Matches the cancellation when the discharge arrives and suppresses the call prompt |
| Missing date or conflicting admission | Holds affected work for review |
| Voicemail or unsuccessful contact | Records the attempt without completing the visit |
| Successful contact with a callback request in the note | Moves the visit to history. The note remains visible there. **No separate callback is created.** |

The application has no live hospital feed, individual staff assignment, EHR write-back or automated outreach. It has not been validated in clinical practice.

## Set up a new installation

Use Python 3.12+ with venv, Docker Compose v2, curl and Ubuntu time zone data. The tested installation used Python 3.14.4 on Ubuntu. Start in a fresh folder with free loopback ports 55432, 58080 and 58100. Use one installation per Docker host. The Compose project name is fixed to `discharge-demo`. If you already run a local copy, use its existing credentials and volume. Run the following from the repository root.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -c requirements.lock -e '.[test]'
python scripts/configure.py
docker compose up -d --wait --wait-timeout 240
python -m followup.demo init
mkdir -p data
curl -fLsS --output data/synthea.zip https://synthetichealth.github.io/synthea-sample-data/downloads/latest/synthea_sample_data_fhir_latest.zip
sha256sum data/synthea.zip
python -m followup.demo import data/synthea.zip
python -m followup.demo seed
python -m followup.review --browser-setup
```

The [Synthea sample](https://synthetichealth.github.io/synthea-sample-data/) used in review had SHA-256 `c5f1f8869e0ce673d0122d4048af66e6b4ca1e11f9483aacbe59988adfd355a8`. The latest archive can change. Verify its provenance before importing. Import only that trusted synthetic source. The archive stays in the ignored data directory. The importer takes up to eight living synthetic patients, writes a limited Patient projection to HAPI FHIR R4, checks each readback, then records an exact local identifier mapping. Repeating the same import and seed preserves existing visits. Seed uses the practice date on first run. Overdue counts will change over time.

## Start an existing installation

Run these commands from the project root in Ubuntu with Docker running. For Windows, enable Docker Desktop integration with WSL.

```bash
docker compose up -d --wait --wait-timeout 240
.venv/bin/python -m followup.review --browser-setup
```

Open <http://127.0.0.1:58100>. On first launch choose a new password of at least 12 characters for **reviewer** in the browser. It opens the worklist immediately. On subsequent visits, sign in with the same account. The explicit `--browser-setup` option is for a trusted single-user computer. Until the first account exists, anyone on that computer with local browser access can claim it. Omit the option for terminal-only setup. The sign-up route is unavailable after the first staff account is created.

On WSL, pass `--open-windows` to open the browser automatically. Stop a foreground launch with Ctrl+C. Stop the data services with `docker compose stop`. The named volume and local credentials survive restarts. Keep your local `.env` file. Removing the volume destroys both databases.

## Walk through the demo

1. Select **Overdue**. Open DEMO-001. Compare the discharge, target, due date and saved policy. This visit starts with a voicemail. Record **No answer** to see the unreachable flag. Staff can still confirm contact or close with a reason.
2. Select **Review & coordination**. Compare DEMO-005, which lacks a discharge date, with the transfer in DEMO-006. Neither offers a home call.
3. Use **Add notice** to enter a correction for DEMO-005. Choose the same patient, visit ID, a past date and Home. The corrected visit has calculated dates and a history entry. **Activity** shows the latest 250 audit entries.
4. Choose a new visit ID for a new event. See [the synthetic profile and all 14 cases](docs/specs/release1.md) before importing test messages.

Create another local login with `.venv/bin/python -m followup.demo user NAME`. All demo staff have the same permissions. Passwords use Argon2, and the database stores session token digests. After five failed attempts wait five minutes. Sessions last eight hours. Worklist actions use session-bound anti-forgery tokens and record versions.

## Verify

```bash
. .venv/bin/activate
python -m pytest -q -p no:cacheprovider tests
FOLLOWUP_INTEGRATION=1 FOLLOWUP_STACK=1 python -m pytest -q -p no:cacheprovider tests
FOLLOWUP_INTEGRATION=1 FOLLOWUP_STACK=1 PYTHONPATH=src python -m unittest discover -s tests -q
python -m pip check
docker compose config -q
```

The first suite works offline with dependencies installed. Database tests use isolated, disposable schemas. The stack check reads already seeded demo patients from PostgreSQL and HAPI. `GET /health` checks application liveness only. For persistent storage verification, restart the data services, wait for readiness and rerun the stack check.

## Boundaries

The application runs on loopback over HTTP. PostgreSQL and HAPI share an internal Docker network. A local gateway exposes PostgreSQL and restricts the FHIR paths to metadata and individual synthetic demo patients. Any local process with access to the allowed FHIR endpoint can read or change demo resources. Use a trusted single-user computer. Do not expose these ports to a network. Application audit events are protected against ordinary edits by a database trigger. A database administrator can change the database.

The app has no AI, API keys, automatic messages, EHR write-back or billing decisions. FHIR supplies synthetic patient identities. Discharges enter through manual entry or a single synthetic HL7 message pasted or uploaded by staff. There is no live feed. Keep the entire stack on a trusted single-user computer.

## Optional browser regression

With the demo seeded and Edge and Python Playwright installed on Windows, run the following in PowerShell in a scratch folder. Substitute the Ubuntu path of the release checkout. The test starts a temporary server on port 58101, uses a separate PostgreSQL schema and removes that schema on exit. It writes harbor.png, phone.png and detail.png in the scratch folder.

```powershell
$repo = "/home/USER/projects/harbor-discharge-followup"
python ("\\wsl.localhost\Ubuntu" + $repo.Replace("/", "\") + "\scripts\browser_test.py") $repo
```

## Contributing and licensing

See [how to contribute](CONTRIBUTING.md) for the synthetic-data policy and a format for reproducible issues. Harbor is licensed under [Apache-2.0](LICENSE). Dependencies, container images and the separately downloaded Synthea sample have their own terms. This repository contains no patient dataset.
