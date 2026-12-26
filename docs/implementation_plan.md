# Dellivery NDR Rescue implementation plan

## Local pilot status

The single-process pilot is implemented. The existing Python HTTP server and SQLite store keep the build runnable with the available dependencies. The React bundle is served from the same origin. Polling and reminders run in the server process. A guard serializes changes for each shipment. SQLite transactions commit operation status, resolution and confirmation events together. On startup, interrupted writes are checked against the TMS before any new work begins.

The console pages through all shipments in groups of 50. It refreshes the active conversation every four seconds and the queue every 20 seconds. Each TMS sync also refreshes up to five eligible resolved shipments. Brand policies and total pilot cost are optional settings. See the README for commands and deployment limits.

## 1. System architecture

Use a small Python service with a persistent SQLite store for a self-contained local pilot. The store schema is designed for a future PostgreSQL migration, but no PostgreSQL adapter is implemented. A typed React/TypeScript operations console calls JSON APIs on the service. A TMS adapter owns all external reads and writes. The service exposes the required evaluation routes behind an environment flag. Docker Compose describes production-like service packaging; local startup does not require Docker.

Data flow: TMS NDR polling or evaluator request → shipment normalization → persisted conversation and timeline → deterministic state machine with optional structured LLM intent classification → validated outcome → one TMS operation → validated response or read-after-write reconciliation → customer confirmation and operator timeline.

## 2. Backend architecture and API contracts

Separate the HTTP server, configuration, persistence, conversation rules, and TMS adapter. Preserve exactly:

- POST /api/eval/conversations: {awb, tms_api_key} → {conversation_id, messages:[{text}]}
- POST /api/eval/conversations/{id}/messages: {text} → {messages:[{text}]}

The second route blocks until any required TMS action has returned or been reconciled. Add read APIs for health, dashboard metrics, filtered shipments, shipment detail/timeline, and takeover/resume; add a protected sync endpoint for TMS NDR polling. Validate all request bodies, bound message sizes, and protect operations routes with an optional bearer token.

## 3. Database schema and data models

Persist normalized shipments, conversations, messages, per-shipment events, and TMS operations. Conversations carry language, state, status, opt-out, human ownership, reminder due/sent markers, resolution, and timestamps. Operations have a unique deterministic key, action, redacted-safe metadata, and started/confirmed/failed/unknown status. Keep customer text only where it is needed for the conversation console; never copy it to application logs. Store the evaluator's TMS key in process memory only, or use a production secret manager; never persist it in SQLite.

## 4. TMS integration strategy

Use the sandbox URL and Bearer key from `data/tms-openapi.txt`, a per-key 30-per-minute limiter shared across clients, GET retries with `Retry-After`, 50-item pagination, explicit timeouts, response-shape checks, and redacted logs. Configure the documented shipment, NDR, re-attempt, address, refusal, prepaid, opt-out, and pincode routes directly because the API publishes text documentation rather than OpenAPI JSON. Do not report an unsupported or unconfirmed operation as successful.

For writes, persist an operation record before dispatch. Send a stable idempotency key only when the API contract confirms support. If a response is lost or malformed, fetch the shipment and compare the requested state. Confirm if the target state is visible; otherwise leave the operation unknown for reconciliation/human review. Never blindly replay an ambiguous write.

## 5. AI agent and conversation management

Use an explicit conversation state machine. NDR-specific opening messages ask for the next actionable detail. Extract intent and slot/address/pincode/landmark fields, validate them deterministically, and only then choose a TMS action. Refusal and abuse close politely; irrelevant input gets a bounded clarification. Confirm customer success only after TMS confirmation. Use a configurable LLM with JSON output for intent extraction, with a deterministic rules fallback when credentials are absent; only words from a fixed logistics vocabulary leave the service. A model suggestion can trigger a follow-up question. All writes require independent rule validation.

## 6. Multilingual support

Detect Tamil and Devanagari scripts first, then Hinglish vocabulary and English. Keep message templates for English, Hindi, Hinglish, and Tamil. Preserve the detected language for subsequent turns. Ask for concrete date/time and address components in that language; do not rely on the model to authorize a write.

## 7. Frontend and operations dashboard

Build a responsive React/TypeScript console with computed backend metrics, shipment search and filters, status indicators, event timeline, conversation history, message composer, and takeover/resume controls. Empty and error states must be useful. Do not seed or hardcode business metrics; all displayed counts come from persisted backend records.

## 8. Reliability, retries, and idempotency

Bound every HTTP request, limit TMS traffic to 30/minute, retry safe reads on 429/5xx/timeouts, and use jittered backoff. Persist operation state before writes, prevent concurrent duplicate dispatches with a unique key, use TMS idempotency only when documented, and reconcile ambiguous results with a read. Persist reminder markers and claim them with an atomic database update so only one reminder is sent even after restart. Keep a periodic worker for due reminders and recover unknown operations for review. Poll NDRs on a configurable interval when a service-level TMS key is configured; the console also supports immediate sync.

### Optional voice worker

The reminder transaction inserts the reminder message, timeline entries and either an operator handoff or a scheduled voice job. SQLite stores one job per conversation. A separate worker performs a fresh open-NDR lookup, checks consent and takes a persistent claim before sending a single Twilio request. It polls by provider call ID for the outcome. A crash during dispatch leaves an unknown result for manual review. STOP, customer replies and operator takeover invalidate the scheduled job. Call scripts are fixed and use the conversation language. Only the destination and configured caller number are sent with the script. Live calls default to disabled. See the README for the isolated self-test.

## 9. Security and PII protection

Never hardcode credentials. Use environment secrets, TLS, request size limits, strict input validation, optional operations bearer auth, and minimal CORS. Send only allowlisted vocabulary to the optional classifier. Exclude customer text and credentials from logs. Honor STOP persistently. Do not promise refunds, discounts, or delivery times that the carrier has not confirmed. Production deployment should use PostgreSQL with encryption at rest, managed secrets, retention controls, role-based access, and audit export.

## 10. Testing and evaluation

Use deterministic unit and integration tests for multilingual intents, validation, STOP, takeover, reminders, timelines, pagination, rate limits, GET retry, write failure, and a write-success/response-loss case. The latter must prove no duplicate operation is sent. Run the supplied 300 conversations through scripts/evaluate.py with a fixed date, a temporary store and a fake TMS. Exercise real endpoint writes separately with scripts/verify_sandbox.py --isolated-tenant. Report intent/outcome/TMS action/language accuracy only from completed runs; separately list unsupported actions and failures.

## 11. Deployment strategy

Provide environment documentation, health checks, Dockerfile, and Compose service definition. Local startup uses the standard-library server and SQLite, with the React bundle built once. Production should replace SQLite with PostgreSQL, run multiple workers behind a TLS reverse proxy, keep the TMS credential in a secret manager, and configure reminder worker concurrency and monitoring. The 300-case bundled conversation evaluation runs locally against a fake TMS; the live verification script uses a fresh tenant with the isolation flag.
