# Dellivery NDR Rescue

[Open reviewer demo](https://dellivery-ndr-rescue-03ox.onrender.com/demo) · [Operator sign-in](https://dellivery-ndr-rescue-03ox.onrender.com/) · [Check service health](https://dellivery-ndr-rescue-03ox.onrender.com/api/health) · [Evaluator API](#evaluation-api)

A multilingual failed-delivery recovery service and operations console. The Python backend supports PostgreSQL for persistent operations and SQLite for local use. The Python process also serves the compiled React and TypeScript console.

[Test logins](#test-logins) · [Feature status](#feature-status) · [Setup](#start-locally) · [Environment template](.env.example) · [System diagram](ARCHITECTURE.md#system-overview) · [Discovery note](docs/discovery.md) · [TMS contract](docs/tms_contract.md) · [AI usage log](#ai-usage-log) · [Verification](docs/verification.md) · [Compose checks](https://github.com/VineelKrishna/dellivery-ndr-rescue/actions/workflows/compose.yml)

## Test logins

**[Open the interactive reviewer sandbox](https://dellivery-ndr-rescue-03ox.onrender.com/demo)** or select **Open reviewer demo** at sign-in. No credentials are needed. The [local demo](http://127.0.0.1:8000/demo) works after setup. Use fictional details only.

1. Select **DEMO-1001** and **Take over**. Send a reply as the operator. Open **Customer chat** and answer it. The agent stays paused while the operator has control.
2. Select **Back to console** and **Resume AI**. Open **Customer chat** again, choose the suggested delivery slot and press send. Return to the console to inspect the resolution and timeline.
3. Choose **Sync sample TMS**. The simulated courier reports delivery for the rescheduled shipment. Under **Rescued rate**, the count increases from one to two deliveries and the illustrative cost falls from ₹8 to ₹4 per rescue. Two additional Hindi and Tamil cases appear. Repeat sync to check that the queue and cost remain unchanged.
4. **Team queue** includes an address case awaiting human help. Try **STOP** in an active customer chat to test opt-out. **DEMO-1003** shows an example voice event. **Reset demo** restores the four starting shipments.

Each page load starts a separate temporary session. Reloading starts over. Sessions last at most one hour and can end earlier if the service restarts or reaches capacity. The sandbox uses the regular conversation rules and a simulated TMS. It accepts valid pincodes except the sample rejection `999999`. The ₹8 total spend is illustrative. No customer, Gemini, Twilio, live shipment or evaluation session is involved.

Private reviewer tokens still open the read-only sample dashboard at [sign-in](https://dellivery-ndr-rescue-03ox.onrender.com/). Only operators need the [operations token](#sign-in-to-operations). Keep both tokens private.

## Feature status

| Category | Requirement | Status | What reviewers can check |
|---|---|---|---|
| Mandatory | M1 · Discovery | Complete | The [discovery note](docs/discovery.md) covers users, the manual workflow, success metrics, scope and risks. |
| Mandatory | M2 · TMS integration | Implemented | The [TMS client](app/tms.py) handles pagination, rate limits, retries and backoff. Idempotency keys and shipment checks prevent duplicate bookings after lost responses. |
| Mandatory | M3 · Conversation agent | Implemented | The [agent](app/agent.py) starts chats by failure reason in the customer's language, confirms slots, address details or prepaid requests, sends one reminder if unanswered and closes politely on refusal or abuse. |
| Mandatory | M4 · Write-back and timeline | Implemented | The [sandbox checks](docs/verification.md#public-release-checks-on-26-december-2026) confirmed re-attempts, address updates, prepaid requests and returns. Each shipment has an event timeline. |
| Mandatory | M5 · Operations console | Implemented | [Try the sandbox](#test-logins) to filter shipments, inspect metrics, take over a chat, send messages as either participant, resume the agent and sync sample deliveries. |
| Mandatory | M6 · Safety | Implemented | The agent restricts model input to approved words and labels, excludes customer text from application logs, avoids refund or discount promises and honors STOP across handoffs. |
| Good-to-have | G1 · Outcome accuracy and cost per rescue | Implemented | The [offline harness](scripts/evaluate.py) passed 300/300 supplied cases with a simulated TMS. The dashboard shows ₹ per rescue when `PILOT_COST_INR` is set and the TMS confirms at least one delivery. |
| Good-to-have | G2 · Brand settings | Configurable | [`BRAND_RULES_JSON`](#configuration) controls the greeting tone, allowed actions and supported languages per brand. |
| Bonus | Outbound voice reminder | Personal demo verified | [Twilio](#outbound-voice-fallback) delivered English and Hindi demo calls. Automatic calling is disabled on Render. Tamil and Hinglish voice checks used simulations only. |
| Bonus | Pincode serviceability | Implemented | Before writing an address, the agent [checks serviceability with the TMS](docs/tms_contract.md). It blocks the update if the result is negative or uncertain. |
| Bonus | Hindi and Tamil scripts | Implemented | The [chat templates](app/agent.py) support Hindi in Devanagari and Tamil in Tamil script, alongside English and Hinglish. |

## Start locally

With the console built and `.env` configured, run `python -m app.main` from the project root and open [the console](http://127.0.0.1:8000). Use Python 3.10 or newer. After editing settings, restart the process. The app loads `.env` automatically and gives existing shell variables priority. Check [health](http://127.0.0.1:8000/api/health) for `eval_enabled`.

On a fresh checkout, copy the template once with `Copy-Item .env.example .env`. Build the frontend with `npm.cmd ci` and `npm.cmd run build` from `frontend`. Skip dependency installation if the existing dependencies are already installed. For development, run `npm.cmd run dev` in that folder with the Python server in a second terminal.

### Persistent operations storage

The live Render service uses Neon PostgreSQL for operations and customer chat. Evaluator sessions use separate SQLite files in every deployment. See [storage and restart behavior](ARCHITECTURE.md#storage-and-restart-behavior) for details.

Leave `DATABASE_URL` empty for local SQLite. To use PostgreSQL, install the driver with `python -m pip install -r requirements.txt`. The Docker image includes it.

1. Use a dedicated PostgreSQL database for one TMS tenant. For Neon, select **Connect** and copy the pooled PostgreSQL URI with TLS enabled. The role needs permission to create the `ndr_ops` schema and its tables.
2. Store the URI as `DATABASE_URL` in the service's private environment settings. Keep the password out of Git, chat, browser URLs and logs. Deploy the image containing the adapter. For local PostgreSQL development use a separate database and put the URI in your private `.env`.
3. Check `/api/health` for `"storage": "postgresql"`. The service creates its tables on startup. Startup fails if the configured database cannot initialize. A failed database health check returns HTTP 503.
4. With TMS polling enabled, the first sync imports the current NDR queue. Subsequent starts reuse the stored conversations and event history. Switching databases does not copy old SQLite chats or historical events. Back up any existing database you need before switching.

The six operations tables store shipments, conversations, messages, events, voice jobs and TMS write history. Evaluator sessions stay in separate SQLite databases. The database URL is excluded from the evaluator configuration. Keep one running application instance for the in-process schedulers.

For PostgreSQL integration tests, set `TEST_POSTGRES_URL` to a loopback PostgreSQL URI for a test role with permission to create databases. Run `python -m unittest discover -s tests -p test_api.py -v` with Python 3.12. The tests create and drop their own randomly named database. The default suite uses temporary SQLite databases.

### Sign in to operations

Open the console and enter the access token for your role. The operations token is the value after `OPS_API_TOKEN=` in the private `.env`. For a fresh installation, generate a unique value with `python -c "import secrets; print(secrets.token_urlsafe(32))"`, set it in `.env`, and restart the server. Keep it private. Use **Sign out** to clear the console. Reloading the page also clears access.

Every operations API request requires a bearer token. `OPS_API_TOKEN` grants full operations access. `REVIEWER_API_TOKEN` must have a different value. Leaving it empty disables reviewer sign-in. The public `/demo` remains available. Its changes apply only to the current sandbox. Neither reviewer path grants access to operator records or real customer links. Treat each customer conversation link as private.

To enable optional reviewer sign-in locally, set `REVIEWER_API_TOKEN` in the private `.env`. For Render, add a secret environment variable with that name and deploy the application. The Render Blueprint generates a separate reviewer token for new Blueprint services. Share the public demo link with reviewers. Use a private channel if they need to test token sign-in.

### Dashboard controls and customer links

Select **OP** or the sidebar **•••** button to check when the queue last updated, pause or resume automatic refresh in this tab, or sign out. Pausing affects the queue and open shipment view in this tab only. Background polling and reminders continue. The refresh arrow reads the saved queue and metrics, preserves the active filters and shows a timestamp on success. **Sync TMS** fetches shipments from the sandbox.

Select a shipment and use **Open chat** to preview the customer view. Use **Chat link** to check the AWB and copy a private link for the current conversation. The dialog offers a native share option on supported devices for non-local links. If the browser blocks clipboard access, the field selects the URL for manual copying. Anyone with the link can read and reply. Verify the recipient before sharing.

The link uses the console origin by default. A link starting with `http://127.0.0.1` works only on this computer. For remote customers, serve the customer chat and its API over HTTPS. If that address differs from the dashboard origin, set `PUBLIC_CHAT_BASE_URL` to the deployed HTTPS origin without a path, credentials or query parameters, then restart. This setting only changes the links. It does not publish the app.

### Physical phone test

Use a trusted Wi-Fi network shared by the computer and phone. From the project root in PowerShell, run the following commands to launch an isolated 15-minute test. This preview serves the built frontend with four synthetic shipments and a simulated delivery service. It does not load the main database or use Twilio, Gemini or the TMS.

```powershell
$wifi = Get-NetIPAddress -InterfaceAlias 'Wi-Fi' -AddressFamily IPv4 | Select-Object -First 1
python scripts/mobile_preview.py --host $wifi.IPAddress
```

Open the entire printed URL in the phone browser. The sign-in form should identify itself as a phone test. Tap **Sign in** using the prefilled test value. Never enter real credentials or customer details into this HTTP preview. The temporary invitation is private to the test. Use the same browser to open chat.

1. Search for `DEMO-1`, open it and switch between **Chat** and **Details**. Rotate to landscape and back. Verify the controls remain reachable and returning to **Queue** keeps the filter.
2. Choose **Open chat** and type `Please reschedule`. Check that the keyboard leaves the input and send button usable. Send the message and check that the latest reply stays visible.
3. Scroll up, wait for a refresh, then check that older messages remain readable. Return to the operator tab and check that the reply appears there too.
4. Stop the preview with Ctrl+C or let it expire. The preview supports queue, filters, shipment details and customer messages. Live sync, operator writes and external sharing are excluded.

For a USB-connected Android device with an existing ADB setup, leave the server on loopback with `python scripts/mobile_preview.py`. Use `adb reverse tcp:8765 tcp:8765` and open the printed link on the phone. Remove this specific forwarding rule with `adb reverse --remove tcp:8765` after testing.

### Gemini and local validation

With the configured model, routine timing, address-change, payment and refusal requests use both the structured classifier and local checks. The model receives ordered, allowlisted delivery words and fixed flow and language labels. STOP, explicit yes/no replies, address collection and human-owned chats stay local. Model-only predictions can ask a follow-up question. Conflicting intents prompt clarification. TMS writes still require local validation.

Expand **Shipment timeline** to see the source on new intent events. **Gemini + rules** indicates agreement. **Gemini follow-up** indicates a model-selected question. **rules fallback** indicates an unavailable or invalid model response or an active cooldown. The app waits 60 seconds after authentication, billing or rate-limit errors and 10 seconds after network errors before trying the model on another eligible turn. It never resubmits the original message automatically. More eligible turns now consume model quota.

### Connect the sandbox

Use the original tenant key for the existing database. Put it in the private `.env` as `TMS_API_KEY=your_key` or start the service in the shell where the variable is already set. Never share this file. Without a service key the stored console data is still readable and the evaluation API can use its own request key.

If you need a new tenant, the following PowerShell commands create one and set its key for this terminal session. Use a separate database for the new tenant because shipment IDs may overlap. Keep this session open while running the service.

```powershell
$tenant = Invoke-RestMethod -Method Post -Uri 'https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants' -ContentType 'application/json' -Body '{"name":"NDR Rescue pilot"}'
$env:TMS_API_KEY = $tenant.api_key
$env:DATABASE_PATH = "./data/new-tenant.sqlite3"
$env:DATABASE_URL = ""
python -m app.main
```

The server keeps running until Ctrl+C. Polling begins at startup with a configured key and repeats after each 300-second interval. A later log with `conversations_started=0` means there were no new conversations to open. Set `NDR_POLL_INTERVAL_SECONDS=0` for manual **Sync TMS** only. Each sync also checks up to five previously resolved shipments for delivery updates. The reminder worker runs separately. Existing conversations keep their original messages. The web chat is at `/chat/{conversation_id}`.

### Repeat delivery failures

Each new NDR on an AWB gets a fresh conversation. The queue shows the latest attempt and the shipment timeline retains earlier events. Replies to old chats cannot change a new delivery. STOP still opts the shipment out. A new failure waits for review if a previous TMS write has an uncertain result.

The service deduplicates by NDR identifier, falling back to attempt number, attempt time, then AWB and reason. It selects the newest attempt in a poll using the attempt number and timestamp when available. Feeds without any distinguishing metadata cannot reliably separate identical failures.

## Server logs

The terminal prints the dashboard URL once at startup. The server writes timestamped JSON lines to `logs/dellivery.log` and creates the directory automatically. Each file rotates at 5 MiB. The five most recent backups have suffixes `.1` through `.5`, newest first. Docker Compose uses the `rescue_logs` volume. Run `docker compose exec rescue tail -n 20 /app/logs/dellivery.log` to read it.

To watch the latest entries in another PowerShell window, run `Get-Content .\logs\dellivery.log -Tail 20 -Wait`. Press Ctrl+C in that window to stop watching. For a quick check of the server, open [health](http://127.0.0.1:8000/api/health).

## Evaluation API

Use `https://dellivery-ndr-rescue-03ox.onrender.com` as the evaluator base URL. Visit `/api/health` before testing to allow a sleeping instance to start. The deployment accepts a sandbox key in the first request. Evaluators do not need the private operations token.

Set `EVAL_ENABLED=true` for evaluation. Disable these routes on shared deployments outside evaluation windows.

POST /api/eval/conversations

Request:

    {"awb":"SHIPMENT_AWB","tms_api_key":"TMS_API_KEY"}

Response:

    {"conversation_id":"...","messages":[{"text":"..."}]}

POST /api/eval/conversations/{id}/messages

Request:

    {"text":"Please deliver tomorrow evening"}

Response:

    {"messages":[{"text":"..."}]}

The first request checks the AWB against the live TMS using the supplied evaluator key. Local evaluation databases are separate from operations and stored under `<DATABASE_PATH>.eval/`, one per TMS base URL and key. Their filenames contain a digest. The evaluator key stays in memory. Evaluation sessions cannot place voice calls, use the operations key as a fallback, or be opened via customer chat.

After a restart, repeat the first request with the same AWB and key to reconnect to the saved attempt. A new NDR starts a fresh chat. Use a dedicated sandbox tenant for independent testing. Using the same TMS tenant as operations can still change the same remote shipment records. For entirely offline testing, run `python scripts/evaluate.py`.

## TMS integration

The sandbox contract is recorded in `data/tms-openapi.txt`. The adapter uses bearer authentication, a shared 30 requests/minute limiter per key, 50-item NDR pages, the documented shipment/NDR routes, pincode serviceability checks, and the documented re-attempt, address, prepaid, RTO, and opt-out write schemas. Writes reuse the persisted operation key through `Idempotency-Key`; ambiguous results are reconciled against shipment state or assigned for human review. Set the returned tenant key in `TMS_API_KEY`; never commit it. See `docs/tms_contract.md` for the request details and key setup.

## Configuration

| Variable | Purpose |
|---|---|
| LOG_FILE | Server log path, defaults to `./logs/dellivery.log` |
| LOG_LEVEL | Minimum severity, defaults to `INFO`. Use `WARNING` for warnings and errors only. |
| DATABASE_PATH | Local SQLite file path and base path for isolated evaluator databases |
| DATABASE_URL | Optional private PostgreSQL URI for operations, with TLS for remote hosts |
| EVAL_ENABLED | Enables the exact evaluation routes |
| OPS_API_TOKEN | Required for full operator access to operations APIs |
| REVIEWER_API_TOKEN | Optional separate access to the synthetic, read-only reviewer demo |
| PUBLIC_CHAT_BASE_URL | Optional HTTPS origin serving the same customer chats |
| TMS_BASE_URL | TMS sandbox or production API base URL |
| TMS_API_KEY | Optional service-level key; evaluator key can be supplied at conversation start |
| TMS_AUTH_HEADER / TMS_AUTH_SCHEME | Documented TMS authentication header and optional scheme |
| TMS_OPENAPI_PATH | Optional machine-readable TMS schema path; this sandbox publishes text docs |
| TMS_*_ROUTE | Documented sandbox route overrides, formatted METHOD:/path |
| TMS_IDEMPOTENCY_HEADER / TMS_IDEMPOTENCY_CONFIRMED | Documented idempotent write header and confirmation |
| LLM_BASE_URL / LLM_API_KEY / LLM_MODEL | Optional OpenAI-compatible chat completions endpoint; rules work without it |
| PILOT_COST_INR | Enter the total verified spend in rupees for the shipments in the operations dashboard. Leave it blank when spend is unknown. The dashboard divides this total by confirmed deliveries and hides the amount until at least one delivery is confirmed. |
| BRAND_RULES_JSON | Optional JSON object keyed by the TMS brand name |
| REMINDER_AFTER_SECONDS | Delay before one persisted reminder is sent |
| NDR_POLL_INTERVAL_SECONDS | TMS polling interval; set to 0 to disable background polling |
| HOST / PORT | Bind address and port; Docker uses 0.0.0.0:8000 |

Example brand policy in `.env`

```dotenv
BRAND_RULES_JSON={"Demo":{"tone":"formal","languages":["en","hi"],"actions":["address","reschedule"]}}
```

Languages are `en`, `hi`, `hinglish` and `ta`. Actions are `reschedule`, `address`, `prepaid` and `refusal`. Omit a list to allow all choices. Restricted languages or actions trigger a handoff. STOP always takes priority. Formal tone adds a customer service introduction.

## Outbound voice fallback

The optional [Twilio Calls API](https://www.twilio.com/docs/voice/api/call-resource) integration makes a short one-way reminder call. It uses [speech synthesis](https://www.twilio.com/docs/voice/twiml/say/text-speech) to ask the customer to reply in the existing delivery chat. The prompt contains no name, tracking number, address or payment information. The call is not recorded. English, Hindi, Hinglish and Tamil templates are available. Hinglish uses Hindi synthesis.

### Preview without a phone call

Run `python scripts/demo_voice.py --language ta`. Choose `en`, `hi`, `hinglish` or `ta`. The preview prints the script and simulates a no-reply conversation, one reminder, call submission and completion. It uses a temporary database, simulated TMS data and a local voice provider. It does not play audio or dial a number.

### Test a real call on your own phone

1. Keep `VOICE_ENABLED=false`. In your private `.env`, set `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` and `TWILIO_FROM_NUMBER` from your [Twilio Console](https://console.twilio.com/). Use a voice-capable, authorized non-Indian caller ID in international format. Check destination permissions and [Twilio's India calling guidelines](https://www.twilio.com/en-us/guidelines/in/voice).
2. Set `VOICE_CONSENTED_NUMBERS` to only your own approved Indian mobile number in +91 format. Never treat sample shipment numbers as permission to call.
3. The personal demo runs from 10:00 until 23:00 IST. For the verified English reminder, use the hosted delivery instructions below. For inline TwiML, the command is `python scripts/demo_voice.py --language en --call-my-number`. Each invocation can place one billable call. This isolated self-test uses a synthetic shipment and a two-second delay. The temporary database is discarded on exit, so the normal pilot cooldown cannot prevent repeated manual self-tests. Verify any uncertain result in Twilio before running it again.

If the custom script is rejected, you can separately run `python scripts/demo_voice.py --call-my-number --trial-template` to test with [Twilio's hosted speech sample](https://www.twilio.com/docs/usage/trials/try-out-voice). This is one additional potentially billable call. It tests the route to your phone using Twilio's sample audio. The custom delivery script still needs separate verification. The demo reports the HTTP status and a numeric provider error code or a general error category when available. No automatic retry occurs.

### Hosted delivery instructions

The project owner received a live English reminder using the Cloudflare Worker URL on this trial account. TwiML Bin creation was unavailable. Other accounts may have different [trial restrictions](https://www.twilio.com/docs/usage/trials/try-out-voice). The standard trial template remains available for a routing test.

1. In the [Cloudflare Workers dashboard](https://developers.cloudflare.com/workers/get-started/dashboard/) create or edit your Worker. Deploy only [scripts/voice_worker.mjs](scripts/voice_worker.mjs). Keep the dashboard and private `.env` local. The Worker returns public, fixed XML and ignores request data. During a call Twilio sends the host call metadata, which can include phone numbers. Use only a host you control.
2. Append `/voice` to your own [workers.dev URL](https://developers.cloudflare.com/workers/configuration/routing/workers-dev/) and open it in a browser. Check that the XML matches `python scripts/demo_voice.py --print-twiml`. The root URL intentionally returns 404.
3. Set `TWILIO_DEMO_TWIML_URL=https://YOUR-WORKER.YOUR-SUBDOMAIN.workers.dev/voice` in your private `.env` with the real lowercase URL. Keep `VOICE_ENABLED=false`. An existing Twilio Bin handler URL is also supported.
4. Run `python scripts/demo_voice.py --twiml-url` to validate the URL format and build the request locally. This makes no network request and cannot confirm trial acceptance.
5. The personal hosted demo uses `TWILIO_DEMO_TWIML_URL`. Only when ready for one potentially billable call to your own number, run `python scripts/demo_voice.py --twiml-url --call-my-number`. Avoid also clicking **Start call** in the Console. Verify the spoken message.

### Test the automatic no-reply sequence

Keep `VOICE_ENABLED=false`. Set `TWILIO_VOICE_URL` to the same Worker base ending in `/voice`. The automatic workflow uses this separate setting. It never uses a personal demo Bin. Leaving the setting empty retains inline TwiML for providers that accept it.

| Language | Script option | Worker route |
|---|---|---|
| English | `--language en` | `/voice` |
| Hindi | `--language hi` | `/voice/hi` |
| Hinglish | `--language hinglish` | `/voice/hinglish` |
| Tamil | `--language ta` | `/voice/ta` |

- `python scripts/demo_voice.py --check-worker` checks GET and POST for every language. It sends no shipment details or credentials and never dials. The fixed XML must match the local prompts. Update both the Python prompts and Worker together.
- `python scripts/demo_voice.py --automatic --language hi` runs an isolated simulation. It creates a synthetic shipment, waits for the chat reminder deadline, runs the normal reminder scheduler and simulates Twilio and TMS responses in a temporary database.
- **Live personal test, one potentially billable call** — add `--call-my-number` to the automatic command only when ready. The test requires a single opted-in number, uses the 10:00–23:00 IST demo window, a one-second reply deadline and a two-second voice delay. It checks the live script, uses the same three fields as the hosted English demo (`From`, `To`, `Url`) and polls Twilio. The temporary test does not add shipments or calls to the operations dashboard. The customer worker retains its timeout, duration limit and recording settings. Verify provider support for those fields before enabling it.

### Enable the pilot worker

Only enable real calls when you have permission to contact the listed recipients. Keep the private credentials above, set `VOICE_CONSENTED_NUMBERS` to a comma-separated list of opted-in Indian mobile numbers, set `VOICE_ENABLED=true` and restart. There is no wildcard. Remove consent by removing the number and restarting. Live dispatch needs access to the original TMS tenant to recheck the open NDR and phone number.

- With calling disabled or the number outside the list, one chat reminder still leads to operator handoff. Previously handed-off chats are never backfilled.
- For eligible customers, `VOICE_DELAY_SECONDS` defaults to 3600 after that reminder. Calls outside the 10 am to 6 pm IST pilot window are scheduled for the next opening. Jobs more than an hour overdue expire.
- A reply, STOP or takeover cancels a scheduled call. If a call is already ringing or in progress, the worker requests cancellation or termination when it can identify the call. It cannot recall an already played message.
- The worker checks for an open shipment, an unchanged number and local opt-outs. It records an attempt before dialing, caps calls at one per conversation and one per number in 24 hours across the database, and never automatically redials. If verification fails, the case goes to an operator.
- When a Worker is configured, the app checks the exact language script before dialing. An unreachable or mismatched route sends the shipment to the team queue without dialing.
- In the NDR queue, **Calls** filters shipments with voice activity, including scheduled jobs. **Filters** lets operators select a specific call status. **Delivery details → Voice reminder** shows the language, schedule, attempt, outcome time and any sanitized rejection details. The timeline records status changes. Counts describe the latest state per job, not billable minutes.
- The server polls the provider for up to five minutes. A completed call does not establish who answered, resolve the conversation or count as a delivery. With no chat reply the case goes to an operator. Unknown outcomes require review. Never put credentials or consent lists in source control.

## AI usage log

The project owner used OpenAI Codex to review the brief, write and debug code, run checks, and draft documentation. The entries below summarize the work by date and the checks behind it.

| Date (December 2026) | Codex contribution | Verification and human input |
|---|---|---|
| 22 | Reviewed the supplied TMS contract, implemented multilingual delivery flows and added checks for ambiguous requests and duplicate bookings. | The owner supplied the pilot data and sandbox documentation. The offline harness passed all 300 sample cases with a simulated TMS. Five separate sandbox shipments covered re-attempt, address correction, prepaid request, return and STOP. |
| 23–25 | Added the Twilio reminder worker, investigated rejected calls and prepared hosted voice instructions. | The owner deployed the Cloudflare Worker and confirmed hearing the English delivery reminder. Tamil and Hinglish checks covered scripts and simulations only. |
| 26 | Separated evaluator sessions from operations, fixed repeat delivery failures and updated the dashboard and Gemini routing. | Tests checked that two evaluator keys and an operator could use the same AWB independently. Browser checks covered sign-in, refresh and chat links at four screen widths. |
| 27 | Added PostgreSQL storage, the [architecture document](ARCHITECTURE.md), and a read-only reviewer dashboard with a public demo link and optional token sign-in. | The owner confirmed the mobile interface worked. The frontend build and 85 local tests passed. The [reviewer test](tests/test_api.py) checks that both paths show only sample data, reject sync requests and never query the operations store. |
| 27 | Extended the public demo with isolated customer and operator interactions using a simulated TMS. | [API tests](tests/test_api.py) check independent reviewer sessions, handoff, sample sync, opt-out, expiration and rejection of credentials from other roles. |

### Gemini in the running app

Gemini 3.1 Flash Lite classified eligible delivery requests using selected delivery words and fixed language and conversation labels. In a local check, Gemini and the rules agreed on a synthetic rescheduling request. On Render, a synthetic postponement request prompted a question about the delivery window. These two checks do not establish accuracy on unseen messages.

A model suggestion alone can trigger a follow-up question. The application enforces consent, validates the requested change and controls all TMS writes. Local rules continue when Gemini is unavailable. See [Gemini and local validation](#gemini-and-local-validation) and the [verification notes](docs/verification.md).

## Verification

- `python -m unittest discover -s tests -v` runs the local unit and HTTP tests with temporary databases.
- Save the [pilot release ZIP](https://github.com/neeraj0786/aiopen-r2-datasets/releases/tag/dellivery-v1) as `data/dellivery_pack_v1.zip`. Run `python scripts/evaluate.py --dataset data/dellivery_pack_v1.zip` to test the sample conversations with a fake TMS and a fixed reference date of 22 December 2026 in India. The language check uses the first response and a script/vocabulary heuristic. Intent is inferred from expected actions for cases with replies. The harness checks exact dates and slots or corrected address fields where applicable. Serviceability is simulated.
- `python scripts/check_dashboard.py` runs the built console in locally installed headless Chrome with synthetic shipments, a simulated clipboard and simulated sharing. Set `CHROME_BIN` if Chrome is installed in a different location.
- `python scripts/verify_sandbox.py --isolated-tenant` creates a fresh hosted sandbox tenant, starts the evaluation API against a temporary database, creates five NDRs and verifies the resulting TMS states. It also checks repeated booking and STOP messages. Omitting the flag writes test records to the configured sandbox tenant.

## Deployment

### Docker Compose

Use a fresh copy of `.env.example` as `.env` with a private operations token. Leave service keys blank for evaluator-only testing. Compose loads the local `.env`, including any configured polling and voice settings. From the project root run the following commands.

```sh
docker compose config --quiet
docker compose up --build --wait
python scripts/check_release.py http://127.0.0.1:8000
docker compose ps
docker compose down
```

The container serves the UI and API on one port. Set `RESCUE_PORT` to change the loopback port. Compose reads `DATABASE_URL` from `.env` if present. The `rescue_data` volume retains evaluator files and any SQLite operations database. The `rescue_logs` volume retains application logs.

### Public evaluator on Render

For a new service, create a Blueprint using [render.yaml](render.yaml) from branch `main`. The template starts one instance with SQLite, an empty operations queue and separate generated `OPS_API_TOKEN` and `REVIEWER_API_TOKEN` secrets. It leaves polling, paid language models and voice calls disabled. The evaluator reads its TMS key from the start request. The public demo at `/demo` works even with an empty operations queue.

To match the live service's storage, set `DATABASE_URL` privately in Render using the [PostgreSQL setup instructions](#persistent-operations-storage). Keep `DATABASE_PATH` writable for the evaluator.

Run `python scripts/check_release.py https://YOUR-SERVICE.onrender.com` to verify health, the console, protected operations and both evaluator routes. Add `--sandbox` only for a trusted deployment. It creates a new sandbox tenant and synthetic shipment, tests the two evaluator POSTs, replays STOP and reads back the TMS opt-out. Disable `EVAL_ENABLED` after evaluation.

The free Render filesystem is temporary. Any SQLite databases and local logs can disappear on restart or spin-down. PostgreSQL operations history survives application redeploys. See [Render free service limitations](https://render.com/docs/free).

### Availability through January 31, 2027

The [live evaluator monitor](https://github.com/VineelKrishna/dellivery-ndr-rescue/actions/workflows/availability.yml) schedules a check every ten minutes through January 31 inclusive (India time). Open a run to see first-response latency and failures. **Run workflow** requests a full check. Automatic checks stop contacting the service after the deadline. The workflow has read-only repository access and needs no application secrets.

* Frequent checks use `/api/live` to verify the web server, reminder thread, polling thread and evaluation flag. They also fetch the sign-in and demo HTML, verify that the operations dashboard rejects anonymous access, and send invalid inputs to both evaluator routes. They create no shipments, conversations, model requests or calls.
* The hourly and manual checks also query `/api/health` to verify storage. Run `python scripts/check_release.py https://dellivery-ndr-rescue-03ox.onrender.com --light` for a check that leaves idle PostgreSQL asleep. Set the Render health check path to `/api/live` after upgrading an existing service.
* A separate [Cloudflare Worker](scripts/availability_worker.mjs) checks only `/api/live` at minutes 1, 11, 21, 31, 41 and 51 UTC. Its trigger is `1,11,21,31,41,51 * * 1,12 *`. It checks for HTTP 200, healthy workers and enabled evaluation. The Worker retries once after 30 seconds for HTTP 502–504, a network error or an unreadable JSON response. It reports disabled evaluation immediately. Check **dellivery-availability → Observability** for `Evaluator online` or a failure.
* Public requests to this Worker cannot start a check. The code stops contacting Render at midnight on February 1, 2027 in India, including for retries and delayed events. After the review window, remove the recurring trigger under **dellivery-availability → Settings → Trigger events** to stop future empty invocations. This Worker needs no credentials and is independent of the voice Worker.
* To test the backup offline with Node.js 22, run `node --test tests/availability_worker.test.mjs`. The tests replace the network and clock to verify the fixed target, failure handling and deadline.
* [GitHub can delay or drop scheduled runs](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule). [Render Free](https://render.com/docs/free) can sleep after 15 idle minutes and take about a minute to wake. A continuously running service would use 744 of the workspace's 750 included hours in January. Check workspace usage before adding other services.
* Keep automatic voice calls off and use manual **Sync TMS** on this free deployment. Frequent dashboard refreshes, database probes or polling can consume [Neon compute](https://neon.com/docs/introduction/plans). Close the operations dashboard when idle. The worker checks persisted operations reminders after waking and skips conversations that already received a reminder or a reply. Sleeping delays delivery. Evaluator sessions and temporary demos can end on restart.

## Known limits

- Use one service tenant per operations database. Evaluator credentials must be supplied again after restart. Historical rows from before the database split stay in place.
- Pincode serviceability is checked through TMS before address writes; the app fails closed if the response does not explicitly confirm it.
- Scheduled delivery is counted as a resolved conversation, not a rescued delivery. Rescued rate is based on shipments whose TMS status is delivered.
- The built-in channel is a WhatsApp-style web chat. No external WhatsApp account is configured. The optional Twilio voice worker is disabled by default.
- The reminder worker is one process-local thread. Use a durable scheduled worker for a multi-instance deployment.
- Local SQLite files are unencrypted. Protect database credentials and restrict access to the storage location.
