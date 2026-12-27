# Dellivery NDR Rescue verification

## Release checks on 27 December 2026

| Check | Result |
| --- | --- |
| [Public application](https://dellivery-ndr-rescue-03ox.onrender.com/) and [interactive demo](https://dellivery-ndr-rescue-03ox.onrender.com/demo) | Both loaded without credentials. The served JavaScript and CSS matched the local production build. The operations API rejected anonymous requests. |
| [Service health](https://dellivery-ndr-rescue-03ox.onrender.com/api/health) | PostgreSQL reported healthy and evaluation was enabled. Both evaluator routes passed input and missing-session checks. The separate write-back results appear [below](#public-release-checks-on-26-december-2026). |
| [Automated checks](https://github.com/VineelKrishna/dellivery-ndr-rescue/actions/runs/52124468236) | The local suite passed 96 Python tests and five Worker tests. GitHub Actions passed the PostgreSQL and Docker Compose jobs. |
| [Sample conversations](../README.md#verification) | The offline harness passed all 300 supplied cases with a simulated TMS. Real delivery outcomes require a separate pilot. |

The dated notes below describe earlier versions of the pilot. Test counts and storage settings changed during development.

## Findings and changes on 22 December 2026

| Area | Finding | Change and evidence |
|---|---|---|
| M1 Discovery | The discovery note lacked the client's pilot thresholds. | Added contact, RTO, re-attempt, time and cost targets. See [discovery](discovery.md). |
| M2 Integration | A shipment response alone can omit the reason and language. The product list could also be mistaken for the shipment. | Combined the matching NDR and shipment, and checked the resulting language and reason on live sandbox records. Rate limiting is shared by clients using the same key. |
| M3 Conversation | The original COD opening was generic. Split answers and negated or ambiguous requests could lead to incorrect actions. | Added a payment question, legacy consent handling, date and slot validation, a separate order verification flow, and restrictions on model suggestions. |
| M4 Write-back | A lost response could produce an uncertain result, and a historical slot could be mistaken for the current booking. | Persist each operation key, check the current requested fields, and recheck pending operations after restart, restored evaluator credentials or manual resume. A booking replay produced one scheduling event in the sandbox. |
| M5 Operations | Large queues were hard to navigate and some filters were incomplete. | Added paging and outcome filtering, refreshed the queue and detail views, and checked all 40 pages over HTTP. |
| M6 Safety | An opted-out conversation could be reopened through operations controls. | STOP blocks further replies and resume. Tests cover operator takeover, the model vocabulary restriction, ambiguous requests and retry behavior. |

## Initial local checks on 22 December 2026

- `python -m unittest discover -s tests` passed 40 tests. They include mocked timeouts, rate limits, a lost response, a restart and redacted model input.
- `python scripts/evaluate.py` passed 300 of 300 supplied scenarios with a simulated TMS. The checks cover outcome, intended TMS action, first reply language, first intent for cases with messages, and date, slot or address details where applicable. The clock is fixed to a Tuesday so the sample offsets are service days. A separate test checks Sunday rejection.
- `python scripts/verify_sandbox.py --isolated-tenant` verified re-attempt, address, prepaid request, return and STOP on five newly created sandbox shipments through the evaluation endpoints. The script reads back each shipment. A prepaid request leaves payment pending.
- `npm.cmd --prefix frontend run build` passed TypeScript compilation and bundling. The server returned the console and chat HTML, JavaScript, CSS, health, dashboard, shipment pages and chat history over HTTP. This check did not exercise a browser visually.
- A temporary copy of the existing database yielded 2,000 distinct shipments, 757 with CUSTOMER_NOT_REACHABLE. All 2,000 conversations were pending. Contact counts reflect messages stored in the web chat. No delivered rescues were recorded, so cost per rescue is undefined.

## Voice bonus update, 23 December 2026

The complete suite passed 53 tests, including 12 dedicated voice tests. The 300-case offline evaluation and the TypeScript/Vite build also passed. The offline preview completed in English, Hindi, Hinglish and Tamil. The live self-test code path was exercised with a simulated HTTPS connection. A read-only sandbox check confirmed that the open shipment and phone matched. Database migration on a temporary copy retained all prior row counts, passed the SQLite integrity check and created zero voice jobs for 2,000 existing shipments.

Tests cover STOP while ringing, cancellation after a reply or takeover, changed numbers, TMS outages, cooldown, duplicate submission, status polling and restart recovery. The live provider remains disabled. No real call was placed or audio evaluated. See the [voice setup and demo](../README.md#outbound-voice-fallback).

## Dashboard and chat checks, 25 December 2026

The frontend production build and all 61 Python tests passed. Visual testing used a temporary local database with 2,000 demo shipments. TMS operations were simulated and live LLM and voice access were disabled.

| Browser | Checks completed |
|---|---|
| Chrome on Windows | Reviewed the desktop queue and tested 320, 390 and 768 pixel wide browser frames. Opened filters, selected a shipment, switched between chat and details, returned to the queue and checked that the takeover notice disappeared. Sent a long demo message and checked wrapping and automatic refresh. |
| Brave on Windows | Expanded the compact overview, resized to desktop width, verified the reply box and timeline control were visible, resumed AI handling, checked that the notice disappeared and opened the customer chat. |

Both browsers use Chromium. This round covered desktop browsers. The project owner later tested the deployed app on a physical phone.

## Live personal voice demo, 25 December 2026

The project owner confirmed receiving the call and hearing the intended English Dellivery reminder using the hosted TwiML demo. The personal demo window is 10:00 to 23:00 IST. The automatic customer worker remains disabled and retains its 10:00 to 18:00 IST window.

## Automatic multilingual voice checks

The deployed Worker returned the expected English, Hindi, Hinglish and Tamil XML over GET and POST. Four synthetic shipments ran through the due-reminder scheduler and the real Worker checks using a simulated TMS and simulated Twilio call submission and polling. Each selected its own language route and ended in the team queue with a completed call. The rescued delivery count stayed at zero.

Tests cover the scheduled job, exact script checks, duplicate status suppression, rejection details, queue filtering, migration of earlier outcomes and isolation from public chat. Dashboard components rendered with simulated completed and rejected outcomes. The new interface has not had a visual browser pass.

Twilio rejected the first personal Hindi scheduler test with HTTP 400, categorized as a trial restriction. After the demo switched to the three fields used in the English test (`From`, `To`, `Url`), the project owner confirmed that the automatic no-reply test completed and the call reached their phone. The exact cause of the initial rejection remains unknown.

This confirms call delivery for the Hindi demo. Spoken Hindi content has not been separately confirmed. Tamil and Hinglish have passed script and simulation checks only. The customer worker retains additional timeout, duration and recording settings that have not been verified live.

## Operations and evaluation checks on 26 December 2026

- All 76 automated tests passed. The 300-case offline run passed every case against the simulated TMS.
- Replayed 2,000 shipment records from a read-only snapshot into a temporary copy. The dashboard totals stayed unchanged and zero new conversations opened.
- Verified two evaluator keys and an operations conversation on the same AWB remained independent. Tests also cover restart, repeated submissions, old chat links, STOP, simultaneous NDRs, rollback and stale voice reminders.
- Checked the configured operations token against a temporary local server. Missing and incorrect tokens returned HTTP 401. The configured token returned HTTP 200. The frontend build and React render checks passed. These checks did not include an interactive browser session, a live TMS write or a phone call.

## Gemini and dashboard checks on 26 December 2026

- One approved synthetic delivery request reached Gemini and returned HTTP 200. Gemini and the rules identified a reschedule request. No TMS action ran. The separate offline suite passed all 81 tests and the simulated TMS evaluation passed all 300 cases.
- The TypeScript and Vite production build passed. Headless Chrome exercised the sign-in screen, menus, pause and resume, manual refresh success and failure, chat link dialog and sign-out at widths of 1440, 1024, 390 and 320 pixels.
- The browser checks used synthetic shipments, simulated sharing and simulated clipboard success and denial. No link was sent. These checks do not verify a public deployment, a physical phone or a device's native share sheet.

## Physical test preparation on 26 December 2026

- The deployed Tamil and Hinglish scripts matched the expected XML over GET and POST. Both offline scheduler previews completed. These checks cover the scripts and scheduling only.
- The temporary phone preview passed a local invitation check, filtered queue lookup, shipment lookup, customer reply and simulated reschedule. Headless Chrome displayed the test sign-in form. These are computer-only checks. Use the [physical phone procedure](../README.md#physical-phone-test) to verify touch controls, rotation and the on-screen keyboard.

## Mobile and voice sign-off on 27 December 2026

- **Physical phone test passed.** The project owner tested the deployed app on a phone and reported no issues.
- **Tamil and Hinglish live calls skipped.** The project owner waived these tests. Live audio quality remains unverified.

## Public release checks on 26 December 2026

The [public repository](https://github.com/VineelKrishna/dellivery-ndr-rescue) and [live service](https://dellivery-ndr-rescue-03ox.onrender.com) were accessible. The [Linux CI run](https://github.com/VineelKrishna/dellivery-ndr-rescue/actions/runs/51982464208) passed the Python tests, built the container and started Compose. The console, API checks, authentication and storage passed. A second health and API check passed after restart.

The deployed service returned HTTP 200 for health with evaluation enabled. Unauthenticated access to the operations dashboard API returned HTTP 401. The following checks used fresh sandbox tenants and synthetic shipments through both evaluator POST routes. Each outcome was independently read back from the TMS.

| Input | Verified outcome |
| --- | --- |
| English date and time | Scheduled one re-attempt even after replay |
| Hinglish address correction | Updated the address, landmark, city and pincode |
| Hindi confirmation | Converted the payment method to prepaid |
| Tamil confirmation | Confirmed return to origin |
| STOP | Persisted opt-out and suppressed the duplicate reply |

The public customer chat endpoint returned HTTP 404 for the four multilingual evaluation conversations. The initial deployment excluded the private operations database and had no service TMS key, Gemini key or voice credentials.

## Render verification on 27 December 2026

The Gemini deployment used the TMS sandbox and Gemini 3.1 Flash Lite with voice calling disabled. At that point the service stored conversations on Render's temporary filesystem.

After deployment, health, frontend, operations authentication and evaluator route checks passed. One synthetic message in a separate evaluator tenant asked to postpone delivery. The rules alone returned a generic menu in an offline comparison. The deployed agent asked for a delivery window, matching the Gemini follow-up for rescheduling. No customer was contacted.

## Docker deployment on 27 December 2026

The [Linux Docker Compose job](https://github.com/VineelKrishna/dellivery-ndr-rescue/actions/runs/52048017615/job/160932129056) validated the Compose configuration, built and started the container, checked writable SQLite and log files, restarted the service and repeated the release checks. Docker was unavailable on the local Windows machine.

The deployed Render service passed a fresh HTTPS check for PostgreSQL health, the HTML page, compiled JavaScript and CSS, protected operations access and evaluator route handling. The check sent no customer messages or calls.

## PostgreSQL checks on 27 December 2026

When PostgreSQL operations storage was introduced, all 84 SQLite suite tests and 12 additional PostgreSQL API checks passed locally. Two independent HTTP server processes read the same 2,000 synthetic shipments, conversation ID, operator message and human takeover state from PostgreSQL 17. The [CI checks](https://github.com/VineelKrishna/dellivery-ndr-rescue/actions/runs/52048017615) passed for PostgreSQL and Docker Compose.

Render started with Neon PostgreSQL in Singapore. The health endpoint reported `postgresql`. The console, operations access control and evaluator routes passed the release checks. Sandbox polling repopulates current shipments. Earlier temporary SQLite conversations were not migrated. Evaluator data and file logs still use local storage.

After importing all 2,000 shipments, the service was restarted. Render logged a second PostgreSQL startup and the dashboard still showed 2,000 shipments. The release checks passed again. The browser session reset during the private chat link comparison, so exact conversation identity across restarts was verified locally only.

## Reviewer and availability checks on 27 December 2026

The live reviewer sandbox accepted a human takeover, an operator message and a customer reply. Automation paused during takeover and resumed when requested. Scheduling a delivery increased resolved shipments from two to three. The simulated TMS then confirmed a second delivery and imported two new cases. The displayed rescue rate changed from 25% to 33.3% and the illustrative cost per delivery fell from ₹8 to ₹4. Repeating the sync preserved both counts. Reset restored the four original cases.

The [release checker and application tests](https://github.com/VineelKrishna/dellivery-ndr-rescue/actions/runs/52099301959) passed on GitHub, including Docker Compose and PostgreSQL checks. Render returned healthy storage, rejected anonymous operations requests and handled the evaluator probes. Automatic calls remained disabled. Operations spend was unset, so the sandbox demonstration does not establish an actual pilot cost.

The [manual GitHub monitor run](https://github.com/VineelKrishna/dellivery-ndr-rescue/actions/runs/52097356953) succeeded. No automatic run appeared in the first three hours. One later request took 17.64 seconds to receive its first response. The full check then passed.

The separate Cloudflare schedule checks only `/api/live`. At 20:01 IST, the scheduled request returned HTTP 502. A direct check then passed after 13.66 seconds. Cloudflare's preview reached the evaluator successfully. The updated Worker retries a temporary failure once after 30 seconds. Its public route returns 404 without contacting Render. All five [Worker tests](../tests/availability_worker.test.mjs) passed locally, including the retry limit and the February 1 midnight IST cutoff.

At 20:11:03 IST, the production cron trigger logged `Evaluator online` on the first attempt. This confirms one successful automatic check. It does not establish continuous uptime or verify database health.

## Limits

The sample pack is public test data. Its language check is heuristic and intent is inferred from the expected action. These checks do not establish accuracy on unseen cases, actual payment completion, or pilot RTO reduction. Live voice checks were limited to personal demos. Gemini verification covered one synthetic message locally and one on Render. External customer messaging and submission to a competition portal were outside this verification. The pilot separates operations storage from per-key evaluation databases and keeps evaluator credentials in memory. Use the original service key with the existing operations database. See the [setup instructions](../README.md).
