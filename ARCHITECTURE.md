# Architecture

Dellivery NDR Rescue turns a failed-delivery event into a customer conversation, a validated TMS action, or an operations handoff. The web console and customer chat are served by the same application.

[Storage](#storage-and-restart-behavior) · [Request flow](#request-and-write-flow) · [Data model](#data-model) · [Dashboard metrics](#dashboard-metrics) · [Architectural trade-offs](#trade-offs-and-operating-limits)

## System overview

```mermaid
flowchart LR
    TMS[TMS sandbox]
    Browser[Operations browser]
    Reviewer[Reviewer browser]
    Customer[Customer browser]
    App[Python HTTP application]
    Agent[Conversation agent and policy rules]
    Model[Optional Gemini intent classifier]
    Store[Operations store]
    PG[(PostgreSQL)]
    Local[(Operations SQLite)]
    Eval[(Evaluator SQLite per tenant)]
    Demo[Static demo records]
    Sandbox[Reviewer agent and simulated TMS]
    Samples[(SQLite in memory per sandbox)]
    Voice[Optional Twilio voice]
    Worker[Process-local background loops]

    App -->|NDR pages and shipment reads| TMS
    Browser -->|Protected operations API| App
    Reviewer -->|Public demo or reviewer sign-in| App
    Customer -->|Private conversation link| App
    Evaluator[Evaluator] -->|Evaluation API| App
    App --> Agent
    Agent -->|Eligible intent classification| Model
    Agent -->|Validated reads and writes| TMS
    App -->|Operations and customer chat| Store
    Store -->|DATABASE_URL set| PG
    Store -->|DATABASE_URL empty| Local
    App -->|Evaluation sessions| Eval
    App -->|Read-only reviewer requests| Demo
    App -->|Interactive sandbox session| Sandbox
    Sandbox --> Samples
    App -->|starts| Worker
    Worker -->|schedule reminders| Agent
    Worker -->|optional approved call| Voice
```

The application serves the built React console, customer chat, operations API, and evaluator API on one HTTP origin. `app/main.py` runs the HTTP server and starts the configured polling, reminder, and voice loops in the same process. TMS access is centralized in `app/tms.py`.

## Storage and restart behavior

The deployed Render service uses Neon PostgreSQL for operations and customer chat. [`Store`](app/store.py) selects one operations backend at startup. The evaluator and reviewer demo have separate data sources.

| Workload | Data source | What survives a restart |
| --- | --- | --- |
| Operations and customer chat with `DATABASE_URL` set | PostgreSQL in the `ndr_ops` schema, using the [Psycopg adapter](app/postgres.py) | Shipments, chats, timelines, pending jobs and write history persist in the configured database across application redeploys. |
| Operations and customer chat with `DATABASE_URL` empty | SQLite at `DATABASE_PATH` | History survives while the file is retained. Docker Compose mounts the `rescue_data` volume for this purpose. |
| [Evaluation API](README.md#evaluation-api) with either backend | One SQLite file under `<DATABASE_PATH>.eval/` per TMS base URL and evaluator key | Session mappings and keys live in memory. After a restart, repeat the start request with the same AWB and key to reconnect if the file and incident still exist. Render can discard these files. |
| Read-only reviewer login | Four [synthetic records](app/reviewer_demo.py) | The app recreates the samples from code on startup. |
| Interactive reviewer sandbox | One [in-memory SQLite store](app/sandbox.py) per session | Each page load creates four cases. A simulated sync imports two more. Reset, expiry, eviction or process restart ends access. |

If PostgreSQL initialization fails, startup stops. The service never switches to an empty SQLite database on a connection error. Once running, `GET /api/health` reports the operations backend in `storage` and returns HTTP 503 if the operations store is unavailable.

Render and Docker use `GET /api/live` to check the HTTP process and the reminder and polling threads without waking PostgreSQL. The [deployment monitor](.github/workflows/availability.yml) checks these workers, the UI entry points, the authentication boundary and evaluator routing every ten minutes during the review period. Hourly and manual checks include database health. A live thread can still be blocked or encounter an upstream error. These checks cannot establish that the TMS will accept a write.

The reminder worker checks each agent's clock once per second. It scans storage on the first tick after startup, then waits until the earliest pending deadline, the configured delay for newly created conversations, or one hour, whichever comes first. Failed scans retry on the next tick. The conditional update in `Store.record_reminder` rechecks eligibility before saving a message. Recovery covers retained operations data and cannot recover an evaluator file lost during spin-down.

Changing backends does not migrate history. A TMS sync imports current incidents but cannot reconstruct earlier chat messages or operator actions. See [persistent storage setup](README.md#persistent-operations-storage).

## Request and write flow

An NDR sync groups failed delivery reports by shipment tracking number (AWB). A new failure can open a fresh conversation on the same shipment. The agent closes an earlier open conversation as superseded and preserves any previously resolved conversation with its original outcome.

For customer messages, rules determine the conversation step and validate any requested action. Gemini may classify eligible, masked intent text. It cannot call tools or commit a TMS write. The application validates consent and required fields, checks pincode serviceability when an address changes, then records and sends the TMS operation.

```mermaid
sequenceDiagram
    participant C as Customer
    participant A as Agent
    participant S as Conversation store
    participant T as TMS

    C->>A: Reply with a delivery request
    A->>A: Apply rules and classify eligible intent
    A->>A: Validate consent and required details
    A->>S: Persist operation with idempotency key
    A->>T: Send documented write and idempotency key
    alt TMS confirms the write
        T-->>A: Confirmed result
        A->>S: Save resolution and timeline events
        A-->>C: Send confirmation
    else Result is ambiguous
        A->>T: Read shipment state to reconcile
        alt State matches requested outcome
            T-->>A: Matching state
            A->>S: Confirm reconciled operation
            A-->>C: Send confirmation
        else Cannot confirm
            A->>S: Mark for human review
            A-->>C: Ask for operator follow-up
        end
    end
```

The evaluator uses the same agent logic and [TMS contract](docs/tms_contract.md). `POST /api/eval/conversations` verifies the supplied key against the requested AWB before opening the evaluator store. `POST /api/eval/conversations/{id}/messages` routes the message to that store through the in-memory session map. Evaluator agents have polling and voice disabled.

## Data model

An AWB identifies one shipment within a TMS tenant. A conversation ID identifies one attempt to resolve a failure on that shipment. This lets the operator see one queue entry per AWB and still inspect the history of earlier attempts. Use a separate operations database for each TMS tenant because the primary key contains only the AWB.

The [schema in `Store._init_db`](app/store.py) defines the same six tables for both backends. The diagram uses `PK` for primary keys and `FK` for foreign keys. Boolean flags use integer values 0 and 1. Times generated by the store use UTC ISO 8601 text. Fields ending in `_json` contain JSON encoded as text.

```mermaid
erDiagram
    SHIPMENTS ||--o{ CONVERSATIONS : has
    SHIPMENTS ||--o{ EVENTS : records
    CONVERSATIONS ||--o{ MESSAGES : contains
    CONVERSATIONS ||--o| VOICE_CALLS : may_schedule
    CONVERSATIONS ||--o{ OPERATIONS : requests
    SHIPMENTS ||--o{ OPERATIONS : targets

    SHIPMENTS {
        text awb PK
        text reason
        text customer_name
        text phone
        text address
        text city
        text pincode
        text landmark
        text status
        text raw_json
        text created_at
        text updated_at
    }
    CONVERSATIONS {
        text id PK
        text awb FK
        text language
        text state
        text status
        boolean opted_out
        boolean human_owned
        text resolution
        text collected_json
        text created_at
        text updated_at
        text reminder_due_at
        boolean reminder_sent
        text resolved_at
    }
    MESSAGES {
        text id PK
        text conversation_id FK
        text role
        text text
        text intent
        text created_at
    }
    EVENTS {
        text id PK
        text awb FK
        text conversation_id
        text kind
        text details_json
        text created_at
    }
    OPERATIONS {
        text idempotency_key PK
        text conversation_id FK
        text awb FK
        text action
        text request_json
        text status
        text response_json
        text error_code
        text created_at
        text updated_at
    }
    VOICE_CALLS {
        text conversation_id PK, FK
        text destination_ref
        text due_at
        text phase
        text call_status
        text started_at
        text provider_id
        boolean cancel_requested
    }
```

### What each row represents

| Table | One row represents | How the application uses it |
| --- | --- | --- |
| `shipments` | One AWB | Sync updates the current fields and `raw_json` snapshot. A confirmed address change updates the address columns. The snapshot can lag behind those columns until the next sync. |
| `conversations` | One thread with a generated UUID | `state` identifies the workflow step, such as `collect_slot`. `status` drives the queue. `collected_json` retains partial answers across messages. `human_owned` controls operator replies independently of queue status. |
| `messages` | One turn in a thread | `role` identifies the customer, assistant or operator. The chat history belongs to the conversation ID, so a later failure starts with separate messages. |
| `events` | One timeline entry for an AWB | The shipment reference is required. The optional `conversation_id` provides context without a foreign key constraint. Shipment status changes can appear without a thread. |
| `operations` | One requested TMS action | The primary key derives from the conversation ID, action and sorted request details. `request_json` retains the values needed to check a disputed outcome. `response_json` can be empty even after confirmation. |
| `voice_calls` | At most one job per conversation | The conversation ID is both the primary key and a foreign key. `phase` tracks worker progress, `call_status` records the outcome and `destination_ref` groups calls by hashed phone number for cooldown checks. |

### Repeat failures and history

[`incident_id`](app/incidents.py) prefers the upstream event ID, then the attempt number, then the attempt time. If all three are absent, it uses the AWB and reason. Two failures with identical fallback values are indistinguishable. The `ndr_received` event stores the selected ID in `details_json.external_id` and can record other IDs from the same poll in `earlier_ids`.

For example, suppose the first attempt on `DEMO-A` ends with a confirmed re-attempt. A later address failure on the same AWB opens a second conversation with empty collected fields. The first keeps its resolution. The operator sees the second chat and the timeline of both attempts. Replaying either known event creates no third thread. A STOP message on the first link still opts out the current thread.

The queue picks the highest conversation `rowid` per AWB. Messages and events also use `rowid` for ordering when timestamps coincide. SQLite supplies it implicitly. PostgreSQL adds a generated identity column to these three tables. Indexes support shipment history, conversation messages, pending reminders, due voice jobs and destination cooldowns.

### Write and recovery rules

| Change | What the store commits together | What happens on retry or interruption |
| --- | --- | --- |
| New incident | Shipment update, prior thread closure when needed, incident marker, new thread and opening message when eligible | SQLite uses `BEGIN IMMEDIATE`. PostgreSQL takes an advisory lock for the AWB within the transaction. The agent checks for a previously seen event while holding the lock. |
| TMS action | The agent saves a `started` operation before calling the TMS. Confirmation commits the operation status, applicable shipment and conversation changes, and timeline events together. | A duplicate key reuses the operation. Recovery checks `started` and `unknown` actions against the TMS. A match becomes `confirmed`. A definite rejection is `failed`. |
| No reply | A conditional update sets `reminder_sent`, records the message and events, and either creates a voice job or requests human takeover. | A second worker cannot claim the same reminder. If a voice worker stops after claiming a call but before saving its provider ID, recovery records an unknown outcome and skips redialing. |

An unresolved write can block a new incident on the same AWB. For example, if the TMS accepts a booking but the response is lost, recovery checks the current booking date and slot. An older matching entry in the shipment history is insufficient. Until the current booking matches, the result remains `unknown` and needs review. Opt-outs have a separate rule. The agent records STOP immediately, even if the TMS cannot confirm it.

### Dashboard metrics

[`Store.dashboard`](app/store.py) calculates operations metrics from different parts of the history. The reviewer demo supplies its own sample values.

| Metric | Records counted |
| --- | --- |
| Total and contacted | Total counts shipment rows. Contacted counts distinct AWBs with a `message_sent` event, even if the customer never replied. |
| Pending, resolved and RTO | Only the latest thread per AWB counts. Pending includes `pending` and `needs_action`. Resolved uses status `resolved`. RTO uses resolution `rto_confirmed`. |
| Rescued rate and cost | The rescue rate is the percentage of shipments whose TMS status indicates delivery. A scheduled re-attempt alone earns no rescue. Cost divides `PILOT_COST_INR` by confirmed deliveries when both the cost and a positive count are available. |
| Average resolution time | The mean of `resolved_at - created_at` across all threads with a resolution timestamp, including earlier attempts. |

## Boundaries and safety

- The [interactive reviewer sandbox](README.md#test-logins) at `/demo` requests a random session token from `POST /api/sandbox/session`. The page keeps it in memory and uses it only under `/api/sandbox/`. Requests select a private workspace before running shared console and chat handlers. Its agent uses local rules, a sample TMS and a separate in-memory database. It has no provider credentials, scheduled workers, public chat links or route to evaluator sessions.
- Sessions expire after one hour. Each session accepts at most 150 write requests. The registry permits 20 new sessions per 10 seconds and retains up to 64 sessions. It evicts the least recently used session at capacity. Reset calls `POST /api/sandbox/end` and reloads the page. The simulated TMS reports a delivery after a re-attempt on the next sync. Those metrics demonstrate the workflow only.
- Every `/api/ops/` request requires a bearer token. `OPS_API_TOKEN` grants operator access. A distinct optional `REVIEWER_API_TOKEN` grants read-only access to [static samples](app/reviewer_demo.py). The public `/api/demo/` endpoints continue to serve those samples and reject writes.
- Customer chat links use unguessable conversation IDs as bearer access. Treat each link as private. Evaluator IDs are resolved through evaluator sessions and cannot be used with customer chat routes.
- [`EvaluationRegistry`](app/main.py) clears the operations database URL and service TMS key from evaluator settings. Its file names use a digest of the TMS base URL and supplied key. Use a separate sandbox tenant for evaluation because sharing a TMS tenant can still affect the same remote shipments.
- Request and application logs avoid message bodies, API keys, and shipment identifiers. Shipment and chat data remain sensitive information in the database.
- The agent records STOP in the conversation store before attempting the TMS opt-out write. STOP still applies across incidents. Other replies on old links cannot change a newer incident. A repeated or ambiguous TMS write is reconciled against shipment state or sent for human review.
- The optional model receives masked, eligible intent text with limited workflow context. Rules still validate requests and control writes. If the model is missing, times out, or returns an unusable result, rule-based handling continues.
- Voice calls are optional and disabled by default. When configured, voice is a reminder path and does not mark a shipment delivered.

## Trade-offs and operating limits

The pilot prioritizes two outcomes when a provider fails. A customer should not receive a duplicate booking or call, and an operator should be able to see what happened. That choice can delay a resolution or leave a call unplaced.

| Decision | Why it fits the pilot | Cost and when to reconsider |
| --- | --- | --- |
| One Python process serves the UI, APIs and background work | One container and one origin simplify deployment. Database records preserve pending work through restarts. | Background work pauses while the service sleeps. Before adding replicas, coordinate scheduling, per-key rate limits and evaluator routing across instances. PostgreSQL locks cover only specific transactions. |
| Poll the TMS and refresh the UI periodically | Polling works with the documented read endpoints. A manual sync lets an operator fetch new failures immediately. | The UI can show stale carrier status. Each sync refreshes up to five eligible resolved shipments. If delivery reporting falls behind, measure the backlog and adjust refresh scheduling within the TMS rate limit. |
| Support SQLite locally and PostgreSQL on Render | Developers can run the app without a database server. PostgreSQL keeps operations history across container replacements. | SQL, ordering and locking behavior must work on two engines. The [CI workflow](.github/workflows/compose.yml) runs the API suite against PostgreSQL as well as the default SQLite suite. |
| Keep common fields in columns and variable TMS data in JSON | Operators can filter by AWB and status while the agent retains upstream details and partial answers. | Sync scans incident IDs inside event JSON. If this scan dominates sync time, move IDs to an indexed table keyed by AWB and incident ID. |
| Isolate evaluation by file and reviewer access by synthetic records | Tests can reuse an operations AWB without opening the operator's chat. Reviewers can inspect the UI without customer data. | Evaluator sessions require a new start request after restart. A shared TMS tenant still permits changes to the same remote shipments. The reviewer demo cannot verify live writes. |
| Let Gemini classify eligible messages and require local validation for actions | The agent can ask a relevant follow-up on unfamiliar phrasing while rules enforce consent and validate fields. | Limited vocabulary can miss context. Disagreement adds a clarification turn. Review misclassifications and handoffs by language before expanding the vocabulary. |
| Record each intended write and reconcile uncertain results | The application and the TMS cannot commit a single transaction. A stable key and a read-back reduce the risk of booking twice after a lost response. | A TMS outage delays confirmation and can block the next incident. Check the outstanding action before resuming automation. |
| Never redial a call with an uncertain outcome | A crash after Twilio accepts a request can hide the provider ID. Skipping a second request reduces repeated contact and charges. | Some customers may receive no call. Unanswered, eligible cases pass to the team queue for follow-up. |

The [API tests](tests/test_api.py) cover repeated failures, tenant separation and concurrent incident creation. The [agent tests](tests/test_agent.py) cover lost write responses and model disagreements. The [voice tests](tests/test_voice.py) cover recovery after a call claim. See [verification results](docs/verification.md) for the scope of the deployment checks.

See the [README](README.md) for setup and feature status, the [implementation plan](docs/implementation_plan.md) for component responsibilities and the [TMS contract](docs/tms_contract.md) for external routes.
