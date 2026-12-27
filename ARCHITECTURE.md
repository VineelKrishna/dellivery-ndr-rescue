# Architecture

Dellivery NDR Rescue turns a failed-delivery event into a customer conversation, a validated TMS action, or an operations handoff. The web console and customer chat are served by the same application.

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
    Voice[Optional Twilio voice]
    Worker[Process-local background loops]

    App -->|NDR pages and shipment reads| TMS
    Browser -->|Protected operations API| App
    Reviewer -->|Read-only synthetic demo| App
    Customer -->|Private conversation link| App
    Evaluator[Evaluator] -->|Evaluation API| App
    App --> Agent
    Agent -->|Eligible intent classification| Model
    Agent -->|Validated reads and writes| TMS
    App -->|Operations and customer chat| Store
    Store -->|DATABASE_URL set| PG
    Store -->|DATABASE_URL empty| Local
    App -->|Evaluation sessions| Eval
    App -->|Reviewer requests| Demo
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
| Reviewer dashboard | Four [synthetic records](app/reviewer_demo.py) | The app recreates the read-only demo from code on startup. |

If PostgreSQL initialization fails, startup stops. The service never switches to an empty SQLite database on a connection error. Once running, `GET /api/health` reports the operations backend in `storage` and returns HTTP 503 if the operations store is unavailable.

Changing backends does not migrate history. A TMS sync imports current incidents but cannot reconstruct earlier chat messages or operator actions. See [persistent storage setup](README.md#persistent-operations-storage).

## Request and write flow

An NDR sync reads the TMS feed, groups events by AWB, and identifies the newest incident. Replayed or older incidents reuse their history. A genuinely new incident gets a new conversation while the earlier conversation remains in the timeline as superseded.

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

Both backends use the same six logical tables. The diagram shows flags as booleans. Both schemas store them as integers.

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

| Table | Purpose |
| --- | --- |
| `shipments` | Latest normalized TMS fields for an AWB plus the upstream record in `raw_json`. |
| `conversations` | One customer thread per delivery incident, including language, workflow state, consent, human ownership, resolution, and reminder scheduling. |
| `messages` | Customer, agent, and operator messages associated with a conversation. |
| `events` | Timestamped incident and workflow timeline entries. `conversation_id` is contextual and is not a database foreign key. |
| `operations` | TMS write request, stable idempotency key, status, response, and error details. |
| `voice_calls` | Optional one-call scheduling and provider status. `destination_ref` is a SHA-256 hash used for per-number cooldown checks. |

SQLite enables foreign keys and WAL for file-backed databases. PostgreSQL uses a small connection pool, the `ndr_ops` schema, transaction-scoped advisory locks for incident and voice coordination, and transaction-local schema selection for compatibility with pooled connections. Incident creation and its timeline marker share a transaction. Conversations, messages, and events have ordering identifiers so records with equal timestamps can still be ordered.

## Boundaries and safety

- Operations API routes require a bearer token. `OPS_API_TOKEN` grants operator access. A distinct `REVIEWER_API_TOKEN` grants read-only access to built-in synthetic shipments, conversations, and aggregate demo metrics. Reviewer requests do not read operations records or call the TMS. Reviewers cannot sync, write replies, take over or resume conversations, or retrieve customer chat links. If a token is unset, its access level is unavailable.
- Customer chat links use unguessable conversation IDs as bearer access. Treat each link as private. Evaluator IDs are resolved through evaluator sessions and cannot be used with customer chat routes.
- [`EvaluationRegistry`](app/main.py) clears the operations database URL and service TMS key from evaluator settings. Its file names use a digest of the TMS base URL and supplied key. Use a separate sandbox tenant for evaluation because sharing a TMS tenant can still affect the same remote shipments.
- Request and application logs avoid message bodies, API keys, and shipment identifiers. Shipment and chat data remain sensitive information in the database.
- The agent records STOP in the conversation store before attempting the TMS opt-out write. STOP still applies across incidents. Other replies on old links cannot change a newer incident. A repeated or ambiguous TMS write is reconciled against shipment state or sent for human review.
- The optional model receives masked, eligible intent text with limited workflow context. Rules still validate requests and control writes. If the model is missing, times out, or returns an unusable result, rule-based handling continues.
- Voice calls are optional and disabled by default. When configured, voice is a reminder path and does not mark a shipment delivered.

## Trade-offs and operating limits

| Choice | Benefit | Cost or limit |
| --- | --- | --- |
| One Python service serves APIs and frontend assets | Simple local and Docker deployment with one origin and no separate frontend service. | Polling and reminders run in-process. A multi-instance deployment needs a durable job scheduler and shared coordination. |
| Relational records with JSON snapshots and event details | Keeps common lookups and relationships explicit while retaining TMS fields that vary. | JSON fields duplicate some shipment data and are less portable for complex cross-database queries. |
| Rules control workflow and TMS writes, with optional Gemini classification | Customer actions stay constrained to validated flows while ambiguous language can receive model assistance. | The model only helps with eligible intent classification. It does not draft every response or independently decide operational actions. |
| Persisted idempotency and read-after-write reconciliation | Reduces duplicate writes and avoids claiming success when TMS state is uncertain. | Local and remote databases cannot share one atomic transaction. An outage can require an operator to resolve an uncertain write. |
| Built-in synthetic reviewer fixtures | Lets a reviewer use a read-only dashboard without access to operations records or credentials. | The sample queue demonstrates the interface and workflow. It does not reflect live shipments. |
| SQLite by default and PostgreSQL for shared persistent storage | Supports local setup and a pooled deployment database through the same store interface. | Hosted SQLite needs a durable mounted file. The app's rate limiter and background loops are process-local. |
| Separate evaluator SQLite files | Keeps evaluator data away from operations records and separates tenants by TMS URL and key digest. | Session routing is in memory, and evaluator files may be temporary on hosted services. The evaluator must open a session again after restart. |

See the [README](README.md) for setup and feature status, the [implementation plan](docs/implementation_plan.md) for component responsibilities and the [TMS contract](docs/tms_contract.md) for external routes.
