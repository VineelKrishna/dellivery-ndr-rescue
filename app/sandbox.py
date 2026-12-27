"""Disposable reviewer workspaces. No application settings or live clients."""
import secrets
import threading
import time
from collections import OrderedDict, deque
from contextlib import contextmanager
from types import SimpleNamespace

from app.agent import Agent
from app.store import Store, now_iso


def _sample(number, name, reason, language):
    return {
        "awb": f"DEMO-{number}", "ndr_id": f"sample-{number}", "customer_name": name,
        "ndr_reason": reason, "preferred_language": language, "status": "ndr",
        "address": "12 Sample Lane", "city": "Bengaluru", "pincode": "560001",
    }


class SampleTMS:
    """Fixed incoming feed and private write-backs, all in memory."""

    def __init__(self):
        self.feed = [
            _sample(1005, "Meera Shah", "COD_NOT_READY", "hi"),
            _sample(1006, "Arun Kumar", "CUSTOMER_NOT_REACHABLE", "ta"),
        ]
        self.changes = {}

    def get_ndrs(self):
        return self.feed

    def check_pincode(self, pincode):
        return pincode != "999999"

    def write_action(self, action, awb, details, key):
        update = dict(details)
        if action == "reschedule":
            # Simulate the courier reporting a delivery on the next sync.
            update["status"] = "delivered"
        elif action == "refusal":
            update["status"] = "rto_confirmed"
        elif action == "opt_out":
            update["opted_out"] = True
        self.changes[awb] = update
        return {"success": True}

    def get_shipment(self, awb):
        return self.changes.get(awb, {})


class Workspace:
    sample_cost = 8  # Illustrative spend in INR for the sample queue.

    def __init__(self):
        self.lock = threading.Lock()
        self.store = Store(":memory:")
        self.tms = SampleTMS()
        config = SimpleNamespace(voice=None, llm_base_url="", llm_api_key="", llm_model="",
                                 reminder_after_seconds=86400, brands={})
        self.agent = Agent(self.store, lambda _, client=self.tms: client, config)
        self.writes_left = 150
        self.expires = time.monotonic() + 3600
        self._seed()

    def _seed(self):
        self.agent.receive_ndr(_sample(1001, "Asha Rao", "CUSTOMER_NOT_REACHABLE", "en"))
        cid, _, _ = self.agent.receive_ndr(_sample(1002, "Kabir Das", "ADDRESS_ISSUE", "hinglish"))
        now = now_iso()
        waiting = self.store.update_conversation(cid, reminder_due_at=now)
        self.agent.send_reminder(waiting)

        # A past reminder, simulated call and subsequent customer reply.
        delivered = _sample(1003, "Nisha Roy", "FUTURE_DELIVERY", "en")
        cid, _, _ = self.agent.receive_ndr(delivered)
        waiting = self.store.update_conversation(cid, reminder_due_at=now)
        self.store.record_reminder(waiting, now, "Please choose a delivery slot.", ("sample", now))
        self.store.finish_voice({"conversation_id": cid, "awb": delivered["awb"], "phase": "scheduled"},
                                "completed", now, reason="simulation")
        self.store.update_conversation(cid, human_owned=False, status="pending")
        self.store.add_event(delivered["awb"], "human_handoff", {}, cid)
        day = "day after tomorrow" if self.agent._today().weekday() == 5 else "tomorrow"
        self.agent.process(cid, f"Please deliver {day} evening")
        self.store.upsert_shipment({**delivered, **self.tms.get_shipment(delivered["awb"])})
        self.store.add_event(delivered["awb"], "shipment_status_changed", {"status": "delivered"}, cid)
        cid, _, _ = self.agent.receive_ndr(_sample(1004, "Dev Sen", "REFUSED", "en"))
        self.agent.process(cid, "Yes")


class SandboxRegistry:
    """Bound memory and serialize each session independently of operations."""

    def __init__(self):
        self._lock = threading.Lock()
        self._sessions = OrderedDict()
        self._starts = deque()

    def _discard(self, key):
        session = self._sessions.pop(key)
        with session.lock:
            session.store.close()

    def start(self):
        with self._lock:
            now = time.monotonic()
            while self._starts and self._starts[0] <= now - 10:
                self._starts.popleft()
            if len(self._starts) >= 20:
                return None
            self._starts.append(now)
            for key in list(self._sessions):
                if self._sessions[key].expires <= now:
                    self._discard(key)
            if len(self._sessions) >= 64:
                self._discard(next(iter(self._sessions)))
            token = secrets.token_urlsafe(32)
            self._sessions[token] = Workspace()
            return token

    def end(self, token):
        with self._lock:
            if token in self._sessions:
                self._discard(token)

    @contextmanager
    def use(self, token):
        with self._lock:
            session = self._sessions.get(token)
            if session and session.expires <= time.monotonic():
                self._discard(token)
                session = None
            if not session:
                raise PermissionError("Sandbox expired. Reload the demo to start again.")
            self._sessions.move_to_end(token)
            session.lock.acquire()
        try:
            yield session
        finally:
            session.lock.release()
