# Dellivery NDR Rescue implementation plan

## Pilot status

The pilot runs one Python service with a React console. The Render deployment stores operations data in Neon PostgreSQL. Local and Docker Compose installations default to SQLite. Both support the same shipment and conversation workflows. See the [architecture diagrams and storage guide](../ARCHITECTURE.md#storage-and-restart-behavior).

The console pages through all shipments in groups of 50. It refreshes the active conversation every four seconds and the queue every 20 seconds. Each TMS sync also refreshes up to five eligible resolved shipments. Brand policies and total pilot cost are optional settings. See the README for commands and deployment limits.

## 1. System architecture

The HTTP server serves the React bundle, customer chat and JSON APIs from one origin. It runs polling, reminders and optional voice calls in background threads. The TMS adapter handles shipment reads and writes. The evaluation routes require `EVAL_ENABLED=true`.

Operations and evaluation use the same conversation logic with separate stores. For each new incident, the agent saves the shipment, conversation, opening message and incident marker in one transaction. After a customer reply, it validates the requested action and confirms the TMS result before reporting success.

## 2. Backend architecture and API contracts

The [evaluation API](../README.md#evaluation-api) exposes two routes.

- POST /api/eval/conversations: {awb, tms_api_key} → {conversation_id, messages:[{text}]}
- POST /api/eval/conversations/{id}/messages: {text} → {messages:[{text}]}

The second route waits for the agent to finish processing the message. If a TMS write remains uncertain after reconciliation, the agent flags it for review. Operations routes require a bearer token. Only operators can sync the TMS, take over a conversation, reply or resume automation.

## 3. Database schema and data models

[`Store`](../app/store.py) manages six [related tables](../ARCHITECTURE.md#data-model) for shipments, conversations, messages, events, TMS operations and voice jobs. Each TMS operation has a unique idempotency key. Both backends commit the confirmed write status, applicable shipment and conversation changes, and timeline events together.

- **PostgreSQL** uses `DATABASE_URL`. The [Psycopg adapter](../app/postgres.py) pools connections, requires TLS for remote hosts and selects the `ndr_ops` schema inside each transaction. Advisory locks coordinate incident creation by AWB and voice claims by destination.
- **SQLite** uses `DATABASE_PATH` when `DATABASE_URL` is empty. File databases use write-ahead logging. Incident creation uses `BEGIN IMMEDIATE` to serialize writers.
- **Evaluation** always uses separate SQLite files under `<DATABASE_PATH>.eval/`. The [evaluation registry](../app/main.py) verifies the AWB with the supplied TMS key and selects a file by the digest of the TMS URL and key. Keys and session mappings stay in memory.

## 4. TMS integration strategy

Use the sandbox URL and Bearer key from `data/tms-openapi.txt`, a per-key 30-per-minute limiter shared across clients, GET retries with `Retry-After`, 50-item pagination, explicit timeouts, response-shape checks, and redacted logs. Configure the documented shipment, NDR, re-attempt, address, refusal, prepaid, opt-out, and pincode routes directly because the API publishes text documentation rather than OpenAPI JSON. Do not report an unsupported or unconfirmed operation as successful.

For writes, persist an operation record before dispatch. Send a stable idempotency key only when the API contract confirms support. If a response is lost or malformed, fetch the shipment and compare the requested state. Confirm if the target state is visible; otherwise leave the operation unknown for reconciliation/human review. Never blindly replay an ambiguous write.

## 5. AI agent and conversation management

Use an explicit conversation state machine. NDR-specific opening messages ask for the next actionable detail. Extract intent and slot/address/pincode/landmark fields, validate them deterministically, and only then choose a TMS action. Refusal and abuse close politely; irrelevant input gets a bounded clarification. Confirm customer success only after TMS confirmation. Use a configurable LLM with JSON output for intent extraction, with a deterministic rules fallback when credentials are absent; only words from a fixed logistics vocabulary leave the service. A model suggestion can trigger a follow-up question. All writes require independent rule validation.

## 6. Multilingual support

Detect Tamil and Devanagari scripts first, then Hinglish vocabulary and English. Keep message templates for English, Hindi, Hinglish, and Tamil. Preserve the detected language for subsequent turns. Ask for concrete date/time and address components in that language; do not rely on the model to authorize a write.

## 7. Frontend and operations dashboard

The operations console reads metrics, shipment lists, timelines and conversation history from the configured operations store. Operators can search, filter, take over, reply and resume automation. The read-only reviewer dashboard uses [synthetic examples](../app/reviewer_demo.py) and never queries the operations store.

## 8. Reliability, retries, and idempotency

Bound every HTTP request, limit TMS traffic to 30/minute, retry safe reads on 429/5xx/timeouts, and use jittered backoff. Persist operation state before writes, prevent concurrent duplicate dispatches with a unique key, use TMS idempotency only when documented, and reconcile ambiguous results with a read. Persist reminder markers and claim them with an atomic database update so only one reminder is sent even after restart. Keep a periodic worker for due reminders and recover unknown operations for review. Poll NDRs on a configurable interval when a service-level TMS key is configured; the console also supports immediate sync.

### Optional voice worker

The reminder transaction inserts the reminder message, timeline entries and either an operator handoff or a scheduled voice job. Both backends enforce one job per conversation through the primary key on `voice_calls.conversation_id`. A worker checks the latest open NDR and consent, claims the job and sends one Twilio request. It polls by provider call ID for the outcome. A crash during dispatch leaves an unknown result for manual review. STOP, customer replies and operator takeover invalidate the scheduled job. Live calls default to disabled. See the [voice demo instructions](../README.md#outbound-voice-fallback).

## 9. Security and PII protection

Keep credentials in private environment settings. Restrict access to the operations database, evaluator files and backups. The agent records STOP before contacting the TMS. The classifier receives only approved delivery words and workflow labels. Application logs exclude customer text and credentials. See [access boundaries](../ARCHITECTURE.md#boundaries-and-safety).

## 10. Testing and evaluation

Use deterministic unit and integration tests for multilingual intents, validation, STOP, takeover, reminders, timelines, pagination, rate limits, GET retry, write failure, and a write-success/response-loss case. The latter must prove no duplicate operation is sent. Run the supplied 300 conversations through scripts/evaluate.py with a fixed date, a temporary store and a fake TMS. Exercise real endpoint writes separately with scripts/verify_sandbox.py --isolated-tenant. Report intent/outcome/TMS action/language accuracy only from completed runs; separately list unsupported actions and failures.

## 11. Deployment strategy

Use one application instance because scheduling, rate limiting and evaluator session routing run inside the process. At startup the agent checks interrupted operations against the TMS before serving requests. PostgreSQL initialization errors stop startup. The [health endpoint](../README.md#persistent-operations-storage) reports the active operations backend.

Docker Compose mounts named volumes for SQLite files and logs. Render stores operations history in Neon, while evaluator files and application logs remain on the temporary filesystem. Switching backends does not transfer old conversations. Follow the [deployment guide](../README.md#deployment) when configuring a new instance.
