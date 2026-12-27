import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str, *, database_url: str = ""):
        self.path = path
        self._pool = None
        self.backend = "postgresql" if database_url else "sqlite"
        if database_url:
            if not database_url.startswith(("postgresql://", "postgres://")):
                raise ValueError("DATABASE_URL must be a PostgreSQL connection URI")
            try:
                from app.postgres import connection_pool
            except ImportError:
                raise RuntimeError("PostgreSQL requires pip install -r requirements.txt") from None
            self._pool = connection_pool(database_url)
        elif path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._lock = threading.RLock()
        # A SQLite :memory: database lives only for the lifetime of its connection.
        self._memory = None
        if not database_url and path == ":memory:":
            self._memory = sqlite3.connect(path, check_same_thread=False)
            self._memory.row_factory = sqlite3.Row
            self._memory.execute("PRAGMA foreign_keys=ON")
        self._local = threading.local()
        self._guards = [threading.RLock() for _ in range(128)]
        try:
            self._init_db()
        except Exception:
            self.close()
            if self._pool is not None:
                raise RuntimeError("PostgreSQL initialization failed. Check DATABASE_URL and schema permissions.") from None
            raise

    def close(self):
        if self._memory is not None:
            with self._lock:
                self._memory.close()
        if self._pool is not None:
            self._pool.close()

    def healthy(self):
        try:
            with self._connect() as con:
                con.execute("SELECT 1 FROM shipments LIMIT 1").fetchone()
            return True
        except Exception:
            return False

    def guard(self, awb):
        return self._guards[hash(awb) % len(self._guards)]

    @contextmanager
    def _connect(self):
        active = getattr(self._local, "transaction", None)
        if active is not None:
            yield active
            return
        if self._memory is not None:
            with self._lock, self._memory as con:
                yield con
            return
        if self._pool is not None:
            from app.postgres import transaction
            with transaction(self._pool) as con:
                yield con
            return
        con = sqlite3.connect(self.path, timeout=15, check_same_thread=False)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("PRAGMA busy_timeout=15000")
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    @contextmanager
    def incident_transaction(self, awb):
        """Commit the shipment, conversation, opening and incident marker together."""
        with self._lock, self._connect() as con:
            if self._pool is None:
                con.execute("BEGIN IMMEDIATE")
            else:
                con.lock("ndr:" + awb)
            self._local.transaction = con
            try:
                yield
            finally:
                del self._local.transaction

    def _init_db(self):
        with self._lock, self._connect() as con:
            if self._pool is not None:
                con.lock("ndr_ops:init")
                con.execute("CREATE SCHEMA IF NOT EXISTS ndr_ops")
            elif self.path != ":memory:":
                con.execute("PRAGMA journal_mode=WAL")
            # Match SQLite's implicit rowid to break ties within one second.
            ordering = "rowid BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE," if self._pool is not None else ""
            schema = """
            CREATE TABLE IF NOT EXISTS shipments (
                awb TEXT PRIMARY KEY,
                reason TEXT NOT NULL DEFAULT 'unknown',
                customer_name TEXT NOT NULL DEFAULT '',
                phone TEXT NOT NULL DEFAULT '',
                address TEXT NOT NULL DEFAULT '',
                city TEXT NOT NULL DEFAULT '',
                pincode TEXT NOT NULL DEFAULT '',
                landmark TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'ndr',
                raw_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS conversations (
                {ordering}
                id TEXT PRIMARY KEY,
                awb TEXT NOT NULL REFERENCES shipments(awb),
                language TEXT NOT NULL DEFAULT 'en',
                state TEXT NOT NULL DEFAULT 'started',
                status TEXT NOT NULL DEFAULT 'pending',
                opted_out INTEGER NOT NULL DEFAULT 0,
                human_owned INTEGER NOT NULL DEFAULT 0,
                resolution TEXT NOT NULL DEFAULT '',
                collected_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                resolved_at TEXT,
                reminder_due_at TEXT,
                reminder_sent INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS ix_conversations_awb ON conversations(awb, created_at);
            CREATE TABLE IF NOT EXISTS messages (
                {ordering}
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL REFERENCES conversations(id),
                role TEXT NOT NULL,
                text TEXT NOT NULL,
                intent TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS ix_messages_conversation ON messages(conversation_id, created_at);
            CREATE TABLE IF NOT EXISTS events (
                {ordering}
                id TEXT PRIMARY KEY,
                awb TEXT NOT NULL REFERENCES shipments(awb),
                conversation_id TEXT,
                kind TEXT NOT NULL,
                details_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS ix_events_awb ON events(awb, created_at);
            CREATE TABLE IF NOT EXISTS voice_calls (
                conversation_id TEXT PRIMARY KEY REFERENCES conversations(id),
                destination_ref TEXT NOT NULL,
                due_at TEXT NOT NULL,
                phase TEXT NOT NULL DEFAULT 'scheduled',
                call_status TEXT NOT NULL DEFAULT 'scheduled',
                started_at TEXT,
                provider_id TEXT,
                cancel_requested INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS ix_voice_due ON voice_calls(phase, due_at);
            CREATE TABLE IF NOT EXISTS operations (
                idempotency_key TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL REFERENCES conversations(id),
                awb TEXT NOT NULL REFERENCES shipments(awb),
                action TEXT NOT NULL,
                request_json TEXT NOT NULL,
                status TEXT NOT NULL,
                response_json TEXT NOT NULL DEFAULT '{}',
                error_code TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS ix_reminders ON conversations(reminder_due_at)
                WHERE status='pending' AND reminder_sent=0;
            CREATE INDEX IF NOT EXISTS ix_voice_ref ON voice_calls(destination_ref, started_at);
            """.replace("{ordering}", ordering)
            if self._pool is not None:
                for statement in schema.split(";"):
                    if statement.strip():
                        con.execute(statement)
                con.execute("CREATE INDEX IF NOT EXISTS ix_latest ON conversations(awb, rowid DESC)")
                return
            con.executescript(schema)
            columns = {row[1] for row in con.execute("PRAGMA table_info(shipments)")}
            if "city" not in columns:
                con.execute("ALTER TABLE shipments ADD COLUMN city TEXT NOT NULL DEFAULT ''")
            if "call_status" not in {row[1] for row in con.execute("PRAGMA table_info(voice_calls)")}:
                con.execute("ALTER TABLE voice_calls ADD COLUMN call_status TEXT NOT NULL DEFAULT 'scheduled'")
                con.execute("""UPDATE voice_calls SET call_status=COALESCE((
                    SELECT json_extract(details_json,'$.status') FROM events
                    WHERE conversation_id=voice_calls.conversation_id AND kind=CASE
                        WHEN voice_calls.phase='done' THEN 'voice_call_finished' ELSE 'voice_call_accepted' END
                    ORDER BY rowid DESC LIMIT 1), CASE WHEN phase='done' THEN 'unknown' ELSE phase END)""")

    def upsert_shipment(self, shipment: dict):
        awb = str(shipment.get("awb") or shipment.get("tracking_number") or shipment.get("shipment_id") or "").strip()
        if not awb:
            raise ValueError("TMS shipment did not contain an AWB or shipment identifier")
        current = now_iso()
        raw_address = shipment.get("address") or shipment.get("customer_address") or ""
        address_obj = raw_address if isinstance(raw_address, dict) else {}
        address = (shipment.get("line1") or address_obj.get("line1") or address_obj.get("address")
                   or (raw_address if isinstance(raw_address, str) else ""))
        customer = shipment.get("customer") if isinstance(shipment.get("customer"), dict) else {}
        city = address_obj.get("city") or shipment.get("city") or ""
        pincode = address_obj.get("pincode") or shipment.get("pincode") or shipment.get("postal_code") or ""
        with self._lock, self._connect() as con:
            con.execute("""
                INSERT INTO shipments(awb,reason,customer_name,phone,address,city,pincode,landmark,status,raw_json,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(awb) DO UPDATE SET reason=excluded.reason,
                    customer_name=excluded.customer_name, phone=excluded.phone,
                    address=excluded.address, city=excluded.city, pincode=excluded.pincode,
                    landmark=excluded.landmark, status=excluded.status,
                    raw_json=excluded.raw_json, updated_at=excluded.updated_at
            """, (
                awb,
                str(shipment.get("ndr_reason") or shipment.get("failure_reason") or shipment.get("reason_code") or shipment.get("reason") or "unknown"),
                str(shipment.get("customer_name") or shipment.get("name") or customer.get("name") or ""),
                str(shipment.get("phone") or shipment.get("phone_number") or customer.get("phone") or ""),
                str(address),
                str(city),
                str(pincode),
                str(address_obj.get("landmark") or shipment.get("landmark") or ""),
                str(shipment.get("status") or "ndr"),
                json.dumps(shipment, ensure_ascii=False, default=str),
                current,
                current,
            ))
        return self.get_shipment(awb)

    def get_shipment(self, awb: str):
        with self._connect() as con:
            row = con.execute("SELECT * FROM shipments WHERE awb=?", (awb,)).fetchone()
            return dict(row) if row else None

    def create_conversation(self, awb: str, language: str = "en", state: str = "started", collected: dict | None = None):
        cid = str(uuid.uuid4())
        current = now_iso()
        with self._lock, self._connect() as con:
            con.execute("""
                INSERT INTO conversations(id,awb,language,state,status,collected_json,created_at,updated_at,reminder_due_at)
                VALUES(?,?,?,?,?,?,?,?,?)
            """, (cid, awb, language, state, "pending", json.dumps(collected or {}, ensure_ascii=False), current, current, None))
        return self.get_conversation(cid)

    def find_open_conversation(self, awb: str):
        with self._connect() as con:
            row = con.execute("""
                SELECT * FROM conversations WHERE awb=? AND status IN ('pending','needs_action')
                ORDER BY rowid DESC LIMIT 1
            """, (awb,)).fetchone()
            return self._conversation_dict(row) if row else None

    def latest(self, awb):
        with self._connect() as con:
            row = con.execute("SELECT * FROM conversations WHERE awb=? ORDER BY rowid DESC LIMIT 1", (awb,)).fetchone()
            return self._conversation_dict(row)

    def has_conversation(self, awb: str):
        with self._connect() as con:
            return con.execute("SELECT 1 FROM conversations WHERE awb=? LIMIT 1", (awb,)).fetchone() is not None

    @staticmethod
    def _event(con, awb, cid, kind, details, now):
        con.execute("INSERT INTO events(id,awb,conversation_id,kind,details_json,created_at) VALUES(?,?,?,?,?,?)",
                    (str(uuid.uuid4()), awb, cid, kind, json.dumps(details), now))

    def record_reminder(self, conversation, now, text, voice_plan=None):
        cid, awb = conversation["id"], conversation["awb"]
        with self._lock, self._connect() as con:
            cursor = con.execute("""UPDATE conversations SET reminder_sent=1, reminder_due_at=NULL, updated_at=?
                                    WHERE id=? AND status='pending' AND opted_out=0 AND human_owned=0
                                    AND reminder_sent=0 AND reminder_due_at IS NOT NULL AND reminder_due_at<=?
                                    AND NOT EXISTS (SELECT 1 FROM messages WHERE conversation_id=conversations.id
                                                    AND role IN ('customer','operator'))""", (now, cid, now))
            if cursor.rowcount != 1:
                return False
            con.execute("INSERT INTO messages(id,conversation_id,role,text,intent,created_at) VALUES(?,?,?,?,?,?)",
                        (str(uuid.uuid4()), cid, "assistant", text, "reminder", now))
            self._event(con, awb, cid, "reminder_sent", {"count": 1}, now)
            self._event(con, awb, cid, "message_sent", {"intent": "reminder", "language": conversation["language"]}, now)
            if voice_plan:
                reference, due = voice_plan
                con.execute("INSERT INTO voice_calls(conversation_id,destination_ref,due_at) VALUES(?,?,?)",
                            (cid, reference, due))
                self._event(con, awb, cid, "voice_call_scheduled",
                            {"due_at": due, "language": conversation["language"]}, now)
            else:
                con.execute("UPDATE conversations SET status='needs_action',human_owned=1 WHERE id=?", (cid,))
                self._event(con, awb, cid, "human_takeover_needed", {"reason": "no_reply_after_reminder"}, now)
            return True

    def voice_jobs(self, now, disabled=False):
        with self._connect() as con:
            return [dict(r) for r in con.execute("""
                SELECT v.*, c.awb FROM voice_calls v JOIN conversations c ON c.id=v.conversation_id
                WHERE v.phase!='done' AND (v.due_at<=? OR v.cancel_requested=1 OR ?)
                ORDER BY v.cancel_requested DESC, v.phase='scheduled', v.due_at LIMIT 25
            """, (now, disabled))]

    def voice_eligible(self, cid):
        with self._connect() as con:
            return con.execute("""SELECT 1 FROM conversations c JOIN voice_calls v ON v.conversation_id=c.id
                WHERE c.id=? AND c.status='pending' AND c.human_owned=0 AND c.opted_out=0
                AND c.reminder_sent=1 AND v.cancel_requested=0 AND v.phase!='done'
                AND NOT EXISTS (SELECT 1 FROM messages WHERE conversation_id=c.id AND role IN ('customer','operator'))
            """, (cid,)).fetchone() is not None

    def opted_out_phones(self):
        with self._connect() as con:
            return [r["phone"] for r in con.execute("""SELECT DISTINCT phone FROM shipments s JOIN conversations c
                                                ON s.awb=c.awb WHERE c.opted_out=1""")]

    def claim_voice(self, job, now, cutoff):
        cid = job["conversation_id"]
        with self._lock, self._connect() as con:
            if self._pool is not None:
                con.lock("voice:" + job["destination_ref"])
            claimed = con.execute("""UPDATE voice_calls SET phase='dispatching', call_status='dispatching', started_at=?
                WHERE conversation_id=? AND phase='scheduled' AND cancel_requested=0 AND due_at<=?
                AND NOT EXISTS (SELECT 1 FROM voice_calls WHERE destination_ref=? AND started_at>=?)
                AND EXISTS (SELECT 1 FROM conversations WHERE id=? AND status='pending' AND opted_out=0 AND human_owned=0)
                AND NOT EXISTS (SELECT 1 FROM messages WHERE conversation_id=? AND role IN ('customer','operator'))
                """, (now, cid, now, job["destination_ref"], cutoff, cid, cid))
            if claimed.rowcount != 1:
                return False
            self._event(con, job["awb"], cid, "voice_call_attempted", {}, now)
            return True

    def track_voice(self, job, sid, status, now):
        with self._lock, self._connect() as con:
            cid = job["conversation_id"]
            con.execute("UPDATE voice_calls SET phase='tracking',provider_id=?,call_status=? WHERE conversation_id=?",
                        (sid, status, cid))
            self._event(con, job["awb"], cid, "voice_call_accepted", {"status": status}, now)

    def voice_progress(self, job, status, now):
        if job["call_status"] == status:
            return
        with self._lock, self._connect() as con:
            cid = job["conversation_id"]
            changed = con.execute("""UPDATE voice_calls SET call_status=?
                WHERE conversation_id=? AND phase='tracking' AND call_status=?""", (status, cid, job["call_status"]))
            if changed.rowcount:
                self._event(con, job["awb"], cid, "voice_call_progress", {"status": status}, now)

    def finish_voice(self, job, status, now, *, http_status=None, code=None, reason=None):
        cid = job["conversation_id"]
        with self._lock, self._connect() as con:
            result = con.execute("UPDATE voice_calls SET phase='done',call_status=? WHERE conversation_id=? AND phase=?",
                                 (status, cid, job["phase"]))
            if not result.rowcount:
                return
            details = {"status": status}
            if http_status is not None:
                details["http_status"] = http_status
            if code is not None:
                details["code"] = str(code)
            if reason:
                details["reason"] = reason
            self._event(con, job["awb"], cid, "voice_call_finished", details, now)
            handoff = con.execute("""UPDATE conversations SET status='needs_action',human_owned=1,updated_at=?
                WHERE id=? AND status='pending' AND opted_out=0 AND human_owned=0
                AND NOT EXISTS (SELECT 1 FROM messages WHERE conversation_id=? AND role IN ('customer','operator'))
                AND NOT EXISTS (SELECT 1 FROM voice_calls WHERE conversation_id=? AND cancel_requested=1)
                """, (now, cid, cid, cid))
            if handoff.rowcount:
                self._event(con, job["awb"], cid, "human_takeover_needed", {"reason": "no_reply_after_voice"}, now)

    def _conversation_dict(self, row):
        if row is None:
            return None
        result = dict(row)
        result.pop("rowid", None)
        result["collected"] = json.loads(result.pop("collected_json") or "{}")
        result["opted_out"] = bool(result["opted_out"])
        result["human_owned"] = bool(result["human_owned"])
        result["reminder_sent"] = bool(result["reminder_sent"])
        return result

    def get_conversation(self, cid: str):
        with self._connect() as con:
            row = con.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
            return self._conversation_dict(row)

    def update_conversation(self, cid: str, **fields):
        allowed = {"language", "state", "status", "opted_out", "human_owned", "resolution", "collected", "resolved_at", "reminder_due_at", "reminder_sent"}
        values = []
        pairs = []
        for key, value in fields.items():
            if key not in allowed:
                raise ValueError("Unsupported conversation field")
            if key == "collected":
                key, value = "collected_json", json.dumps(value, ensure_ascii=False)
            if key in {"opted_out", "human_owned", "reminder_sent"}:
                value = int(bool(value))
            pairs.append(key + "=?")
            values.append(value)
        pairs.append("updated_at=?")
        values.append(now_iso())
        values.append(cid)
        with self._lock, self._connect() as con:
            con.execute("UPDATE conversations SET " + ",".join(pairs) + " WHERE id=?", values)
            if fields.get("human_owned") or fields.get("opted_out") or fields.get("status") in {"resolved", "closed"}:
                con.execute("UPDATE voice_calls SET cancel_requested=1 WHERE conversation_id=? AND phase!='done'", (cid,))
        return self.get_conversation(cid)

    def add_message(self, cid: str, role: str, text: str, intent: str = ""):
        row = self.get_conversation(cid)
        if not row:
            raise KeyError("Conversation not found")
        mid = str(uuid.uuid4())
        current = now_iso()
        with self._connect() as con:
            con.execute("INSERT INTO messages(id,conversation_id,role,text,intent,created_at) VALUES(?,?,?,?,?,?)",
                        (mid, cid, role, text, intent, current))
            if role in {"customer", "operator"}:
                con.execute("UPDATE voice_calls SET cancel_requested=1 WHERE conversation_id=? AND phase!='done'", (cid,))
        return {"id": mid, "conversation_id": cid, "role": role, "text": text, "intent": intent, "created_at": current}

    def list_messages(self, cid: str):
        with self._connect() as con:
            return [dict(r) for r in con.execute("""SELECT id, conversation_id, role, text, intent, created_at
                FROM messages WHERE conversation_id=? ORDER BY rowid""", (cid,))]

    def add_event(self, awb: str, kind: str, details: dict | None = None, cid: str | None = None):
        eid = str(uuid.uuid4())
        current = now_iso()
        with self._connect() as con:
            con.execute("INSERT INTO events(id,awb,conversation_id,kind,details_json,created_at) VALUES(?,?,?,?,?,?)",
                        (eid, awb, cid, kind, json.dumps(details or {}, ensure_ascii=False, default=str), current))
        return {"id": eid, "awb": awb, "conversation_id": cid, "kind": kind, "details": details or {}, "created_at": current}

    def list_events(self, awb: str):
        with self._connect() as con:
            rows = con.execute("SELECT * FROM events WHERE awb=? ORDER BY rowid", (awb,)).fetchall()
            return [{"id": r["id"], "awb": r["awb"], "conversation_id": r["conversation_id"], "kind": r["kind"],
                     "details": json.loads(r["details_json"]), "created_at": r["created_at"]} for r in rows]

    def has_event(self, awb: str, kind: str, external_id: str):
        with self._connect() as con:
            rows = con.execute("SELECT details_json FROM events WHERE awb=? AND kind=?", (awb, kind)).fetchall()
            return any(external_id in self._event_ids(row) for row in rows)

    @staticmethod
    def _event_ids(row):
        details = json.loads(row["details_json"])
        return (str(details.get("external_id")), *details.get("earlier_ids", []))

    def link_incident(self, event_id, cid):
        with self._connect() as con:
            con.execute("UPDATE events SET conversation_id=? WHERE id=? AND kind='ndr_received'", (cid, event_id))

    def conversation_reason(self, conversation):
        with self._connect() as con:
            row = con.execute("""SELECT details_json FROM events WHERE awb=? AND conversation_id=?
                                 AND kind='conversation_started' ORDER BY rowid LIMIT 1""",
                              (conversation["awb"], conversation["id"])).fetchone()
        if row:
            return json.loads(row["details_json"]).get("ndr_reason", "unknown")
        return (self.get_shipment(conversation["awb"]) or {}).get("reason", "unknown")

    def known_incidents(self):
        # Include events imported before conversations were linked to ndr_received.
        with self._connect() as con:
            return {(row["awb"], source)
                    for row in con.execute("SELECT awb,details_json FROM events WHERE kind='ndr_received'")
                    for source in self._event_ids(row)}

    def begin_operation(self, key: str, cid: str, awb: str, action: str, request: dict):
        current = now_iso()
        payload = json.dumps(request, sort_keys=True, ensure_ascii=False, default=str)
        with self._lock, self._connect() as con:
            inserted = con.execute("""INSERT INTO operations(idempotency_key,conversation_id,awb,action,request_json,status,created_at,updated_at)
                        VALUES(?,?,?,?,?,'started',?,?) ON CONFLICT(idempotency_key) DO NOTHING""",
                        (key, cid, awb, action, payload, current, current)).rowcount
            row = con.execute("SELECT * FROM operations WHERE idempotency_key=?", (key,)).fetchone()
            result = dict(row)
            result["request"] = json.loads(result.pop("request_json"))
            result["response"] = json.loads(result.pop("response_json") or "{}")
            return result, inserted == 1

    def finish_operation(self, key: str, status: str, response: dict | None = None, error_code: str = ""):
        with self._lock, self._connect() as con:
            con.execute("UPDATE operations SET status=?,response_json=?,error_code=?,updated_at=? WHERE idempotency_key=?",
                        (status, json.dumps(response or {}, ensure_ascii=False, default=str), error_code, now_iso(), key))

    def operation(self, key: str):
        with self._connect() as con:
            row = con.execute("SELECT * FROM operations WHERE idempotency_key=?", (key,)).fetchone()
            if not row:
                return None
            out = dict(row)
            out["request"] = json.loads(out.pop("request_json"))
            out["response"] = json.loads(out.pop("response_json") or "{}")
            return out

    def confirm_operation(self, key, resolution, reconciled=False):
        current = now_iso()
        with self._lock, self._connect() as con:
            changed = con.execute("""UPDATE operations SET status='confirmed',updated_at=?,error_code=''
                                     WHERE idempotency_key=? AND status!='confirmed'""", (current, key))
            if not changed.rowcount:
                return
            op = con.execute("SELECT * FROM operations WHERE idempotency_key=?", (key,)).fetchone()
            cid, awb = op["conversation_id"], op["awb"]
            if op["action"] in ("reschedule", "refusal"):
                status = "reattempt_scheduled" if op["action"] == "reschedule" else "rto_confirmed"
                con.execute("UPDATE shipments SET status=?,updated_at=? WHERE awb=?", (status, current, awb))
            if op["action"] == "address":
                d = json.loads(op["request_json"])
                con.execute("UPDATE shipments SET address=?,city=?,pincode=?,landmark=?,updated_at=? WHERE awb=?",
                            (d["address"], d["city"], d["pincode"], d["landmark"], current, awb))
            if op["action"] != "opt_out":
                con.execute("""UPDATE conversations SET status='resolved',state='resolved',human_owned=0,resolution=?,resolved_at=?,
                               updated_at=?,reminder_due_at=NULL WHERE id=? AND opted_out=0""", (resolution,current,current,cid))
            for kind, fields in (("tms_operation_confirmed", {"action": op["action"], "reconciled": reconciled}),
                                 ("conversation_resolved", {"resolution": resolution})):
                self._event(con, awb, cid, kind, fields, current)

    def has_uncertain_write(self, awb):
        with self._connect() as con:
            return con.execute("""SELECT 1 FROM operations WHERE awb=? AND status IN ('started','unknown')
                                  AND action!='opt_out' LIMIT 1""", (awb,)).fetchone() is not None

    def interrupted_operations(self, awb=None):
        query = "SELECT awb,idempotency_key FROM operations WHERE status IN ('started','unknown')"
        with self._connect() as con:
            rows = con.execute(query + " AND awb=?", (awb,)) if awb else con.execute(query)
            return [dict(r) for r in rows]

    def refresh_candidates(self, limit=5):
        with self._connect() as con:
            return [row["awb"] for row in con.execute("""SELECT s.awb FROM shipments s JOIN conversations c ON c.rowid=(
                SELECT rowid FROM conversations WHERE awb=s.awb ORDER BY rowid DESC LIMIT 1)
                WHERE c.status='resolved' AND c.resolution!='rto_confirmed' AND lower(s.status) NOT LIKE 'delivered%'
                ORDER BY s.updated_at,s.awb LIMIT ?""", (limit,))]

    def list_shipments(self, query="", reason="", status="", limit=50, offset=0, resolution="", voice=""):
        clauses, values = [], []
        if query:
            clauses.append("(lower(s.awb) LIKE lower(?) OR lower(s.customer_name) LIKE lower(?))")
            values.extend([f"%{query}%", f"%{query}%"])
        if reason:
            clauses.append("lower(s.reason) LIKE lower(?)")
            values.append(f"%{reason}%")
        if status:
            clauses.append("c.status=?")
            values.append(status)
        if resolution:
            clauses.append("c.resolution=?")
            values.append(resolution)
        if voice == "any":
            clauses.append("v.call_status IS NOT NULL")
        elif voice:
            clauses.append("v.call_status=?")
            values.append(voice)
        source = """ FROM shipments s LEFT JOIN conversations c ON c.rowid=(
                     SELECT rowid FROM conversations WHERE awb=s.awb ORDER BY rowid DESC LIMIT 1)
                     LEFT JOIN voice_calls v ON v.conversation_id=c.id"""
        if clauses:
            source += " WHERE " + " AND ".join(clauses)
        with self._connect() as con:
            total = con.execute("SELECT COUNT(*) AS n" + source, values).fetchone()["n"]
            rows = con.execute("""SELECT s.awb,s.reason,s.customer_name,s.pincode,s.status,c.id AS conversation_id,
                    c.status AS conversation_status,c.resolution,v.call_status AS voice_status""" + source +
                    " ORDER BY c.created_at DESC NULLS LAST,s.awb LIMIT ? OFFSET ?", values + [limit, offset]).fetchall()
            return {"items": [dict(r) for r in rows], "total": total}

    def shipment_detail(self, awb: str):
        shipment = self.get_shipment(awb)
        if not shipment:
            return None
        with self._connect() as con:
            row = con.execute("SELECT * FROM conversations WHERE awb=? ORDER BY rowid DESC LIMIT 1", (awb,)).fetchone()
        conversation = self._conversation_dict(row) if row else None
        if conversation:
            conversation["messages"] = self.list_messages(conversation["id"])
        shipment.pop("raw_json", None)
        return {"shipment": shipment, "conversation": conversation, "timeline": self.list_events(awb)}

    def dashboard(self, pilot_cost=None):
        with self._connect() as con:
            total = con.execute("SELECT COUNT(*) n FROM shipments").fetchone()["n"]
            contacted = con.execute("SELECT COUNT(DISTINCT awb) n FROM events WHERE kind='message_sent'").fetchone()["n"]
            latest = """WITH current AS (SELECT * FROM conversations WHERE rowid IN
                        (SELECT MAX(rowid) FROM conversations GROUP BY awb)) """
            resolved = con.execute(latest + "SELECT COUNT(*) n FROM current WHERE status='resolved'").fetchone()["n"]
            rto = con.execute(latest + "SELECT COUNT(*) n FROM current WHERE resolution='rto_confirmed'").fetchone()["n"]
            rescued = con.execute("""SELECT COUNT(*) n FROM shipments
                                      WHERE lower(status) IN ('delivered','delivered_successfully','delivered successfully')""").fetchone()["n"]
            pending = con.execute(latest + "SELECT COUNT(*) n FROM current WHERE status IN ('pending','needs_action')").fetchone()["n"]
            duration = ("EXTRACT(EPOCH FROM (resolved_at::timestamptz - created_at::timestamptz))"
                        if self._pool is not None else "(julianday(resolved_at)-julianday(created_at))*86400.0")
            avg = con.execute(f"""SELECT AVG({duration}) n
                                  FROM conversations WHERE resolved_at IS NOT NULL""").fetchone()["n"]
            voice_counts = {r["call_status"]: r["n"] for r in con.execute(latest + """
                SELECT call_status,COUNT(*) AS n FROM voice_calls
                JOIN current ON current.id=voice_calls.conversation_id GROUP BY call_status""")}
            return {"voice_counts": voice_counts,
                    "rescued_count": rescued, "cost_per_rescue": round(pilot_cost / rescued, 2) if rescued and pilot_cost is not None else None,
                    "total_ndr_shipments": total, "customers_contacted": contacted, "resolved_shipments": resolved,
                    "rescued_percentage": round((100.0 * rescued / total), 1) if total else 0.0,
                    "average_resolution_seconds": round(avg) if avg is not None else None,
                    "pending_conversations": pending, "rto_count": rto}

    _REMINDER_FILTER = """status='pending' AND opted_out=0 AND human_owned=0
                          AND reminder_sent=0 AND reminder_due_at IS NOT NULL
                          AND NOT EXISTS (SELECT 1 FROM messages WHERE conversation_id=conversations.id
                                          AND role IN ('customer','operator'))"""

    def next_reminder_due(self):
        with self._connect() as con:
            row = con.execute("SELECT MIN(reminder_due_at) AS due FROM conversations WHERE "
                              + self._REMINDER_FILTER).fetchone()
            return row["due"]

    def due_reminders(self, now: str):
        with self._connect() as con:
            rows = con.execute("SELECT * FROM conversations WHERE " + self._REMINDER_FILTER
                               + " AND reminder_due_at<=?", (now,)).fetchall()
            return [self._conversation_dict(r) for r in rows]
