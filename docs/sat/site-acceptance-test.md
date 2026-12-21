# Site acceptance test (SAT): Gate 5

Gate 5 is passed when a site acceptance test, run at a pilot site with the client's witness, is signed by Opcare
and the client. The platform does the bookkeeping: it builds the test from the site's configuration, takes its own
values at the moment the field readings are made, judges the resilience tests from its own records, issues a PDF
that it certifies, and checks the signed file when it comes back. The service is `platform/daq_platform/sat.py`;
the screens are under **Acceptance**.

The dress rehearsal on the gated-community twin, `pilots/gated-community/sat_rehearsal.py` (GC.14, a CI job of its
own), runs the whole procedure below and writes the protocol, issued and signed PDFs.

## Before the site visit

1. **Make the SAT.** Acceptance › New SAT, once every source is configured and running. The tests are built from
   what is configured at that moment (see *Tests* below). Engineers can change the tolerances and windows under
   `settings` through the API (`PUT /api/sat/{id}`) while the SAT is not yet issued.
2. **Send the protocol.** *Download the protocol (PDF)* gives every test with its procedure and acceptance criterion
   and empty results, marked PROTOCOL. The client agrees it before the visit.
3. **Name the signatories.** One person for Opcare and one for the client, with their position.
4. **Agree the time windows.** C.01 cuts the link between the edge and the platform for at least `min_outage_s`
   (default 300 s). C.02 cuts the power of the platform and edge computers. Both need the site's permission.

## On site

| Step | Who | In the platform |
|---|---|---|
| Start | Opcare engineer | *Start the test*: records the configuration as found (sources and revisions, users, alarm rules, reports) and starts sampling the sources every 5 s |
| A: points | Engineer + client witness | For each sampled point, read the device's own display (or a handheld tool), type the reading, *Record the readings*. The platform takes its value, quality and time at the same moment and compares. With the plant steady, a whole source can be read in one go |
| B: alarms | Engineer + operator | Bring about each alarm on the device or by simulation, check it on the screen, acknowledge, return to normal. *Evaluate* finds it in the alarm record |
| B: notifications, reports, screens | Engineer | Check that the on-call people receive the alarms; produce each report; open each screen; *Pass (witnessed)* |
| C.01 link loss | Engineer + site IT | *Open the window*, pull the link (or stop the broker), restore it after the agreed time, *Close the window*, then *Evaluate* once the sources are back |
| C.02 power cut | Engineer + site electrician | *Open the window*, cut the power, restore it, and *Close the window* once the platform answers again |
| D.01 pen test | Engineer | Run `python security/pentest/run.py ... --sat <SAT id>` (see `security/README.md`): the report is attached to D.01 |
| D.02 hardening | Engineer + site IT/OT | Tick each item of the site checklist (`docs/security/hardening.md`), or n/a with a reason |
| D.3.nn control | Granted operator + approver | Send each listed command with a reason; a second person approves critical points; check the device |
| Punch list | Engineer | Every failed test gets an item: **A** blocks acceptance, **B** must be fixed by an agreed date, **C** is an observation |

*Evaluate from the platform's records* fills A.00, B.1.nn, B.2, B.3.nn, C.01–C.05, D.01 and D.3.nn from what the
platform recorded. It can be pressed as often as needed. A window test keeps its result once it has one, and
opening its window again repeats the test.

## Issue, sign, upload

1. **Issue for signature** (admin). The platform refuses while a test has no result, a failed test has no punch
   item, an A item is open, or a signatory's name is missing. The issued PDF has the results, the field readings,
   the platform's measurements, the punch list and two empty signature fields. The platform certifies it, so after
   that only signatures and form filling are allowed. Results can no longer be changed. If the client finds an
   error, *Reopen as a new revision*.
2. **Sign.** Opcare and the client each sign their field with a digital signature (PAdES). For example, in Adobe
   Acrobat Reader: open the file › *Tools* › *Certificates* › *Digitally sign* › draw the box over your field ›
   choose your digital ID (a company ID, or one made in Reader). Any tool that signs a PDF field incrementally
   works (Acrobat, Foxit, pyHanko, most qualified e-signature services). A picture of a signature (*Fill & Sign*)
   is not a digital signature and is refused.
3. **Upload the signed PDF** (admin). The platform accepts it only if all of the following hold:
   - the file begins with the issued PDF byte for byte (signing only appends);
   - its own certification is intact and is its own;
   - `opcare_signature` and `client_signature` both carry a valid signature;
   - nothing was changed after a signature beyond filling in the form.

   Whether the signers' certificates are trusted is reported, not required, because each side signs with its own
   ID. The check, with each signer's name, is kept with the SAT and in the audit log.
4. **Gate 5** (*Acceptance › the SAT*, or `GET /api/sat/{id}/gate`) is passed when the SAT is signed, every test
   passed, is n/a or failed with a B or C punch item, and no A item is open.

## Tests

| Id | Test | Decided by |
|---|---|---|
| A.00 | Every enabled source connected | the platform |
| A.nn | One per source: a sample of its points against field readings. All points of a source with up to 20; otherwise 2 % spread over them, at least 10 and at most 30. Tolerance: 1 % of the reading, at least 0.01; on/off and text points must be equal | readings + the platform |
| B.1.nn | Each alarm rule active and cleared during the SAT | the alarm record |
| B.2 | On-call people notified, each message within 60 s, none failed | the notification log |
| B.3.nn | Each report produced during the SAT, figures checked | the report record + witness |
| B.4 | Screens show live values | witness |
| C.01 | Link loss: outage seen within 60 s, every source back within 120 s, share of the outage's data that reached the platform | the platform's 5-second samples |
| C.02 | Power cut: every source back within 300 s, configuration unchanged | samples (a gap is the power cut) + configuration |
| C.03 | Latency: 95 % of values within 2 s of their time stamp | the platform (last 5 minutes) |
| C.04 | No batch missing, no message rejected | the platform's counters |
| C.05 | Uptime ≥ 99.5 % since the start, leaving out the C.01/C.02 outages | the platform's minute record |
| D.01 | Penetration test on site, no failed check | the attached report |
| D.02 | Site hardening checklist | the site's IT/OT team |
| D.3.nn | Each writable control point: a command executed with its read-back | the command record |

## API

`GET/POST /api/sat`, `GET/PUT/DELETE /api/sat/{id}`, `POST /api/sat/{id}/start|evaluate|issue|reopen`,
`POST /api/sat/{id}/tests/{test}` (`points`, `result`, `remarks`, `witness`, `window`, `checklist`, `attachment`),
`POST /api/sat/{id}/punch`, `PUT /api/sat/{id}/punch/{item}`, `GET /api/sat/{id}/pdf`,
`POST /api/sat/{id}/signed` (the PDF as the body), `GET /api/sat/{id}/gate`.
Engineers run the test. Admins issue, reopen, upload the signed file and delete an unissued SAT. Viewers can read.
Every step is in the audit log (`sat.*`).
