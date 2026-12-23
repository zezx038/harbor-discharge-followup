# Release 1 · synthetic acceptance record

These are assumptions for a local simulation. Only staff decide whether a real-world follow-up would be appropriate. No workflow here certifies compliance or eligibility.

## Calendar and staff behavior

Edit `practice.toml` in the repository root. An accepted discharge and a verified correction each save the current settings, reference and source-check date. A correction preserves the original receipt time. Prior values remain in history. Editing the file does not silently rewrite existing visits. A saved time zone controls a visit's priority.

| Draft | Example or event | Expected behavior |
|---|---|---|
| 1 | Monday 2027-01-04 | Target Jan 6 and due Jan 11. Count from the following day. |
| 2 · A | Sunday Jan 3 | Keep Sunday Jan 10 due. Show Friday Jan 8 as the last workday. |
| 3 | Jan 4 at 23:50 local | Use Jan 4, independent of receipt time. |
| 4 | Jan 5 UTC, still Jan 4 in Chicago | Use Jan 4. A date without a time is already local. |
| 5 · B | Jan 4, received Jan 14 | Overdue with a late-notice flag. Keep contact available. |
| 6 | Repeated delivery or identical discharge | One visit with its original dates. A conflicting reuse of the message ID is refused. |
| 7 | Verified correction | Recompute dates. Record old and new values. Leave inactive visits inactive. |
| 8 | A13 cancellation | Keep the history, suppress calls and honor a cancellation received before the discharge. |
| 9 · C | Voicemail | Log the attempt and leave open. |
| 10 · C | Two unsuccessful attempts | Flag unreachable. Staff may confirm contact or close with a reason. |
| 11 | New admission on day three | Pause earlier active visits. A new discharge gets its own dates. Ambiguous same-day order requires review. |
| 12 | Staff confirm death | End active prompts for that patient. Suppress future notices. Retain history. |
| 13 · D | Facility transfer | Route to coordination. No home call prompt. |
| 14 | Missing, unreadable or future date | Review with no invented date. |

`due_days` counts calendar days. `target_days` skips weekends and the configured `holidays`. The sample calendar is illustrative and incomplete. Set `zone` to an IANA time zone. `show_workday` controls the working-day hint and `mark_late` controls the receipt flag. `unreachable_after` sets the number of failed attempts. `transfer_codes` sets the local coordination list. These settings cannot trigger automatic closure, make outreach happen or authorize billing.

The late and overdue boundaries are strictly after the due day. An earlier missed target raises priority. [CMS APCM](https://www.cms.gov/medicare/payment/fee-schedules/physician-fee-schedule/advanced-primary-care-management-services) describes conditional follow-up when clinically indicated. [CMS TCM](https://www.cms.gov/medicare/payment/fee-schedules/physician-fee-schedule/care-management/transitional-care-management-services) describes a separate contact measure. Both references were checked by an assistant on 2026-12-23. The two-day worklist target and attempt threshold are local choices. Independent domain validation remains open.

## Synthetic intake

Use the generated DEMO facility, the displayed S- identifier and one stable visit ID per encounter. Only exact facility and patient ID matches are accepted. The profile is deliberately narrow. It accepts one UTF-8 HL7 v2.5 test message at a time, at most 64 KiB. MSH-11 must be T. See `src/followup/adt.py` for the parser and generator. PV1-44 and PV1-45 use YYYYMMDD or YYYYMMDDHHMMSS with a numeric offset. The web form generates the same event types.

| Message | Handling |
|---|---|
| A03 | Use PV1-45 discharge date, PV1-36 disposition and PV1-19 visit. Home is 01. Unknown dispositions require review. |
| A08 | Supply the full corrected date and disposition with the original visit and a fresh message ID. A correction arriving first blocks contact until verified. |
| A13 | Match the visit and cancel. A different discharge after cancellation requires review and a new visit ID. |
| A01 | Use the next visit ID and PV1-44 admission date. A late notice still pauses earlier visits. Conflicting plausible dates hold affected calls for review. |

**Review & coordination** counts visits and unresolved notices separately. Resolve a wrong or superseded notice with a reason only after checking the synthetic source. Resolution does not rewrite a visit. Use a verified correction to release a review hold. Conflicting inactive discharges never silently reopen. An admission already recorded before a contradictory discharge keeps older visits inactive. Invalid dates normalize to missing, so two unreadable dates for the same visit and disposition can be treated as duplicates. No raw ADT is retained.

The log records staff, action, UTC time, changed dates and reasons. Sessions expire after eight hours. An old form cannot apply a second attempt after another change. For manual exploration, avoid confirming death unless you intend to permanently suppress the synthetic patient in this demo.
