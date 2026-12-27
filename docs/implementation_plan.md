# Dellivery NDR Rescue implementation plan

## Pilot status

The pilot runs one Python service with a React console. The Render deployment stores operations data in Neon PostgreSQL. Local and Docker Compose installations default to SQLite. Both support the same shipment and conversation workflows. See the [system diagram](../ARCHITECTURE.md#system-overview), [data model](../ARCHITECTURE.md#data-model) and [architectural trade-offs](../ARCHITECTURE.md#trade-offs-and-operating-limits).

The console pages through all shipments in groups of 50. It refreshes the active conversation every four seconds and the queue every 20 seconds. Each TMS sync also refreshes up to five eligible resolved shipments. Brand policies and total pilot cost are optional settings. See the README for commands and deployment limits.

## 1. System architecture

The Python server delivers the React bundle, customer chat and JSON APIs from one origin. It runs polling, reminders and optional voice calls in background threads. The TMS adapter handles shipment reads and writes. The evaluation routes require `EVAL_ENABLED=true`.

Operations and evaluation use the same conversation logic with separate stores. For each new incident, the agent saves the shipment, conversation, opening message and incident marker in one transaction. After a customer reply, it validates the requested action and confirms the TMS result before reporting success.

## 2. Backend architecture and API contracts

The [evaluation API](../README.md#evaluation-api) exposes two routes.

- POST /api/eval/conversations: {awb, tms_api_key} → {conversation_id, messages:[{text}]}
- POST /api/eval/conversations/{id}/messages: {text} → {messages:[{text}]}

The second route waits for the agent to finish processing the message. If a TMS write remains uncertain after reconciliation, the agent flags it for review. Operations routes require a bearer token. Only operators can sync the TMS, take over a conversation, reply or resume automation.

## 3. Database schema and data models

[`Store`](../app/store.py) manages six [related tables](../ARCHITECTURE.md#data-model) for shipments, conversations, messages, events, TMS operations and voice jobs. Each TMS operation has a unique idempotency key. Both backends commit the confirmed write status, applicable shipment and conversation changes, and timeline events together.

An AWB can have several conversations. The queue displays the latest one, the chat shows its messages, and the timeline spans all incidents for that AWB. The [repeat failure example](../ARCHITECTURE.md#repeat-failures-and-history) explains how the service recognizes replays and preserves previous resolutions.

- **PostgreSQL** uses `DATABASE_URL`. The [Psycopg adapter](../app/postgres.py) pools connections, requires TLS for remote hosts and selects the `ndr_ops` schema inside each transaction. Advisory locks coordinate incident creation by AWB and voice claims by destination.
- **SQLite** uses `DATABASE_PATH` when `DATABASE_URL` is empty. File databases use write-ahead logging. Incident creation uses `BEGIN IMMEDIATE` to serialize writers.
- **Evaluation** always uses separate SQLite files under `<DATABASE_PATH>.eval/`. The [evaluation registry](../app/main.py) verifies the AWB with the supplied TMS key and selects a file by the digest of the TMS URL and key. Keys and session mappings stay in memory.

## 4. TMS integration strategy

The [TMS adapter](../app/tms.py) uses the [sandbox contract](tms_contract.md) for routes and payloads. Operations use the configured `TMS_API_KEY`. Evaluators supply their own key when opening a session. Clients in one process share a limit of 30 requests per minute per base URL and key. The adapter reads NDRs in pages of 50 and validates the responses.

For writes, the agent records the intended action before dispatch. If the outcome is uncertain, the agent reads back the shipment and compares the requested fields. For example, a re-attempt must match the current date and slot requested by the customer. An older booking in the history cannot confirm a new request.

## 5. AI agent and conversation management

The [agent](../app/agent.py) selects an opening question from the failure reason and saves partial answers across turns. Rules validate consent, delivery windows, address details and brand permissions. Gemini can classify eligible messages. A model suggestion alone can trigger a follow-up question. Conflicting classifications prompt clarification. The agent continues with local rules during provider failures.

## 6. Multilingual support

The agent uses the TMS language preference when available and checks customer replies for Tamil and Devanagari script or Hinglish vocabulary. Templates cover English, Hindi, Hinglish and Tamil. The conversation stores the selected language for subsequent turns.

## 7. Frontend and operations dashboard

The operations console reads [dashboard metrics](../ARCHITECTURE.md#dashboard-metrics), shipment lists, timelines and conversation history from the configured operations store. Operators can search, filter, take over, reply and resume automation. The [interactive reviewer sandbox](../README.md#test-logins) gives each session a temporary store and simulated courier so reviewers can try both sides of a conversation. The optional read-only reviewer login uses [static examples](../app/reviewer_demo.py). Both reviewer paths keep operations data private.

## 8. Reliability, retries, and idempotency

The adapter allows up to four attempts for transient GET failures. It retries ambiguous or rate-limited writes only when idempotency support is configured and a key is supplied, with at most three attempts using that key. Backoff includes jitter and accounts for `Retry-After`. The agent rechecks interrupted operations against shipment state. See [write and recovery rules](../ARCHITECTURE.md#write-and-recovery-rules) for transaction boundaries and reminder claims.

### Optional voice worker

The reminder transaction inserts the reminder message, timeline entries and either an operator handoff or a scheduled voice job. Both backends enforce one job per conversation through the primary key on `voice_calls.conversation_id`. A worker checks the latest open NDR and consent, claims the job and sends one Twilio request. It polls by provider call ID for the outcome. A crash during dispatch leaves an unknown result for manual review. STOP, customer replies and operator takeover invalidate the scheduled job. Live calls default to disabled. See the [voice demo instructions](../README.md#outbound-voice-fallback).

## 9. Security and PII protection

Keep credentials in private environment settings. Restrict access to the operations database, evaluator files and backups. The agent records STOP before contacting the TMS. The classifier receives only approved delivery words and workflow labels. Application logs exclude customer text and credentials. See [access boundaries](../ARCHITECTURE.md#boundaries-and-safety).

## 10. Testing and evaluation

The [CI workflow](../.github/workflows/compose.yml) runs the default suite against SQLite, repeats the API contract suite against PostgreSQL and checks the Docker Compose service after restart. The [offline harness](../scripts/evaluate.py) exercises 300 supplied conversations with a fixed date and simulated TMS. The [sandbox script](../scripts/verify_sandbox.py) checks actual TMS writes in a separate tenant when invoked with `--isolated-tenant`. See the [verification notes](verification.md) for results and limits.

## 11. Deployment strategy

Use one application instance because scheduling, rate limiting and evaluator session routing run inside the process. At startup the agent checks interrupted operations against the TMS before serving requests. PostgreSQL initialization errors stop startup. The [health endpoint](../README.md#persistent-operations-storage) reports the active operations backend.

Docker Compose mounts named volumes for SQLite files and logs. Render stores operations history in Neon, while evaluator files and application logs remain on the temporary filesystem. Switching backends does not transfer old conversations. Follow the [deployment guide](../README.md#deployment) when configuring a new instance.
