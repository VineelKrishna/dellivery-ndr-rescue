import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import Mock, patch
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


_test_data = tempfile.TemporaryDirectory()
os.environ["DATABASE_URL"] = ""
os.environ["DATABASE_PATH"] = str(Path(_test_data.name) / "api.sqlite3")
os.environ["EVAL_ENABLED"] = "true"
os.environ["OPS_API_TOKEN"] = "test-ops-token"
os.environ["VOICE_ENABLED"] = "false"
os.environ["BRAND_RULES_JSON"] = "{}"
os.environ["LLM_API_KEY"] = ""
os.environ["APP_ENV"] = "development"
os.environ["TMS_API_KEY"] = ""
os.environ["NDR_POLL_INTERVAL_SECONDS"] = "0"

from app import main as api  # noqa: E402


class APIContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("TEST_POSTGRES_URL"):
            from postgres_fixture import postgres_operations
            cls.enterClassContext(postgres_operations(api, os.environ["TEST_POSTGRES_URL"]))
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        api._stop.set()
        _test_data.cleanup()

    def create_conversation(self, awb):
        shipment = api.store.upsert_shipment({"awb": awb, "ndr_reason": "customer unavailable"})
        cid, messages = api.agent.start(shipment)
        self.assertTrue(messages[0]["text"])
        return cid

    def request(self, path, method="GET", body=None, authorization="Bearer test-ops-token"):
        headers = {"Content-Type": "application/json"}
        if path.startswith(("/api/ops/", "/api/sandbox/")) and authorization:
            headers["Authorization"] = authorization
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = Request("http://127.0.0.1:" + str(self.port) + path, data=data, method=method, headers=headers)
        try:
            with urlopen(req, timeout=5) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            return error.code, json.loads(error.read().decode("utf-8"))

    def test_operations_require_configured_bearer_token(self):
        for auth in (None, "Bearer wrong", "test-ops-token"):
            self.assertEqual(401, self.request("/api/ops/dashboard", authorization=auth)[0])
            self.assertEqual(401, self.request("/api/ops/sync", "POST", {}, auth)[0])
        self.assertEqual((200, {"authorized": True}), self.request("/api/ops/session"))
        with patch.object(api, "settings", replace(api.settings, ops_api_token="")):
            self.assertEqual(401, self.request("/api/ops/session")[0])
            self.assertEqual(401, self.request("/api/ops/sync", "POST", {})[0])
            self.assertEqual(200, self.request("/api/health")[0])

    def test_public_demo_and_reviewer_are_read_only_and_isolated(self):
        with patch.object(api, "settings", replace(api.settings, reviewer_api_token="test-reviewer")), \
                patch.object(api, "store") as operations:
            for prefix, auth in (("/api/demo", None), ("/api/ops", "Bearer test-reviewer")):
                with self.subTest(prefix=prefix):
                    def get(resource):
                        return self.request(prefix + resource, authorization=auth)

                    self.assertEqual(4, get("/dashboard")[1]["total_ndr_shipments"])
                    self.assertEqual(["DEMO-1001", "DEMO-1002", "DEMO-1003", "DEMO-1004"],
                                     [item["awb"] for item in get("/shipments")[1]["items"]])
                    self.assertEqual(1, get("/shipments?voice=completed")[1]["total"])
                    status, detail = get("/shipments/DEMO-1003")
                    self.assertEqual(200, status)
                    self.assertTrue(detail["timeline"])
                    self.assertNotIn("chat_origin", detail)
                    self.assertEqual(404, get("/shipments/DEMO-9999")[0])
                    self.assertEqual(403, get("/shipments/PRIVATE-1")[0])
                    self.assertEqual(403, self.request(prefix + "/sync", "POST", {}, auth)[0])
            self.assertEqual([], operations.mock_calls)

    def sandbox(self):
        status, data = self.request("/api/sandbox/session", "POST", {}, None)
        self.assertEqual(201, status)
        token = data["token"]
        self.addCleanup(api.sandboxes.end, token)

        def request(resource, body=None):
            return self.request("/api/sandbox/" + resource, "GET" if body is None else "POST",
                                body, "Bearer " + token)
        return token, request

    def test_interactive_sandbox_sync_chat_handoff_and_isolation(self):
        with patch.object(api, "store") as live, patch.object(api, "agent") as live_agent, \
                patch.object(api, "TMSClient") as tms, patch.object(api, "evaluations") as evaluation:
            token, first = self.sandbox()
            _, second = self.sandbox()
            self.assertEqual(401, self.request("/api/ops/dashboard", authorization="Bearer " + token)[0])
            self.assertEqual(401, self.request("/api/sandbox/ops/dashboard", authorization=None)[0])
            self.assertEqual(401, self.request("/api/sandbox/ops/dashboard")[0])
            self.assertEqual(404, first("eval/conversations", {})[0])
            self.assertEqual(404, first("ops/shipments/PRIVATE-1")[0])
            self.assertEqual(4, first("ops/shipments")[1]["total"])
            self.assertEqual(1, first("ops/shipments?q=Asha")[1]["total"])
            self.assertEqual(2, first("ops/sync", {})[1]["conversations_started"])
            self.assertEqual(0, first("ops/sync", {})[1]["conversations_started"])
            self.assertEqual(6, first("ops/shipments")[1]["total"])
            self.assertEqual(4, second("ops/shipments")[1]["total"])
            item = "ops/shipments/DEMO-1001"
            detail = first(item)[1]
            self.assertNotIn("chat_origin", detail)
            cid = detail["conversation"]["id"]
            operator = "ops/conversations/" + cid
            customer = "chat/conversations/" + cid
            self.assertEqual(404, second(customer)[0])
            self.assertEqual(404, second(operator + "/takeover", {})[0])
            self.assertEqual(409, first(operator + "/messages", {"text": "early"})[0])
            self.assertTrue(first(operator + "/takeover", {})[1]["human_owned"])
            self.assertEqual([], first(customer + "/messages", {"text": "hello"})[1]["messages"])
            self.assertEqual(200, first(operator + "/messages", {"text": "Which day?"})[0])
            self.assertEqual("Which day?", first(customer)[1]["messages"][-1]["text"])
            self.assertFalse(first(operator + "/resume", {})[1]["human_owned"])
            from datetime import date
            with patch.object(api.Agent, "_today", return_value=date(2026, 12, 22)):
                reply = first(customer + "/messages", {"text": "Please deliver tomorrow evening"})
            self.assertTrue(reply[1]["messages"])
            self.assertEqual("reattempt_scheduled", first(item)[1]["conversation"]["resolution"])
            before = first("ops/dashboard")[1]
            self.assertEqual(3, before["resolved_shipments"])
            self.assertEqual((1, 8.0), (before["rescued_count"], before["cost_per_rescue"]))
            self.assertEqual(200, first("ops/sync", {})[0])
            self.assertEqual("delivered", first(item)[1]["shipment"]["status"])
            after = first("ops/dashboard")[1]
            self.assertEqual((2, 4.0), (after["rescued_count"], after["cost_per_rescue"]))
            self.assertEqual("pending", second(item)[1]["conversation"]["status"])
            self.assertEqual(200, first("end", {})[0])
            self.assertEqual(401, first(item)[0])
            for dependency in (live, live_agent, tms, evaluation):
                self.assertEqual([], dependency.mock_calls)

    def test_sandbox_stop_expiry_and_write_limit(self):
        token, request = self.sandbox()
        cid = request("ops/shipments/DEMO-1002")[1]["conversation"]["id"]
        customer = "chat/conversations/" + cid + "/messages"
        self.assertTrue(request(customer, {"text": "STOP"})[1]["messages"])
        self.assertEqual([], request(customer, {"text": "Hi"})[1]["messages"])
        self.assertEqual(409, request("ops/conversations/" + cid + "/resume", {})[0])
        with api.sandboxes.use(token) as workspace:
            self.assertIsNone(workspace.agent.settings.voice)
            self.assertFalse(workspace.agent.settings.llm_api_key)
            workspace.writes_left = 0
        self.assertEqual(429, request("ops/sync", {})[0])
        with api.sandboxes.use(token) as workspace:
            workspace.expires = 0
        self.assertEqual(401, request("ops/dashboard")[0])

    def test_eval_isolated_from_operations_other_keys_and_customer_chat(self):
        awb = "API-1"
        ops = self.create_conversation(awb)
        self.request("/api/ops/conversations/" + ops + "/takeover", "POST", {})
        endpoint = "/api/eval/conversations"
        clients = {"eval-one": Mock(), "eval-two": Mock()}
        for client in clients.values():
            client.get_case.return_value = {"awb": awb, "ndr_id": "event", "preferred_language": "en",
                                            "reason_code": "CUSTOMER_NOT_REACHABLE"}
            client.write_action.return_value = {"success": True}

        def start(key):
            status, result = self.request(endpoint, "POST", {"awb": awb, "tms_api_key": key})
            self.assertEqual(200, status, result)
            return result["conversation_id"]

        def stop(cid):
            return self.request(endpoint + "/" + cid + "/messages", "POST", {"text": "STOP"})

        with patch.object(api, "TMSClient", side_effect=lambda config, key: clients[key]):
            first, second = start("eval-one"), start("eval-two")
            self.assertEqual(3, len({ops, first, second}))
            self.assertEqual(first, start("eval-one"))
            tenant = api.evaluations.session(first)
            self.assertIsNone(tenant.settings.voice)
            self.assertEqual("", tenant.settings.database_url)
            self.assertEqual("sqlite", tenant.store.backend)
            self.assertNotIn("eval-one", str(tenant.store.path))
            self.assertEqual(1, len(tenant.store.list_messages(first)))
            self.assertIsNone(api.store.get_conversation(first))
            self.assertEqual(404, stop(ops)[0])
            chat = "/api/chat/conversations/" + first
            self.assertEqual(404, self.request(chat)[0])
            self.assertEqual(404, self.request(chat + "/messages", "POST", {"text": "STOP"})[0])
            with patch.object(api, "evaluations", api.EvaluationRegistry(api.settings)):
                self.assertEqual(404, stop(first)[0])
                self.assertEqual(first, start("eval-one"))
                status, result = stop(first)
                self.assertEqual((200, {"messages": []}), stop(first))
        self.assertEqual(200, status)
        self.assertEqual(["text"], list(result["messages"][0].keys()))
        self.assertIn("opted out", result["messages"][0]["text"].lower())
        clients["eval-one"].write_action.assert_called_once()
        clients["eval-two"].write_action.assert_not_called()
        self.assertFalse(api.evaluations.session(second).store.latest(awb)["opted_out"])
        self.assertTrue(api.store.latest(awb)["human_owned"])

    def test_sync_distinguishes_attempts_and_preserves_history_and_stop(self):
        awb = "REPEAT"
        client = Mock()
        client.get_shipment.return_value = {}
        one = {"awb": awb, "ndr_id": "one", "attempt_no": 1, "reason_code": "CUSTOMER_NOT_REACHABLE"}
        two = {**one, "attempt_no": 2, "ndr_id": "two", "reason_code": "ADDRESS_ISSUE"}
        client.get_ndrs.return_value = [one, one]
        self.assertEqual((2, 1), api._run_sync(client))
        old = api.store.latest(awb)["id"]
        self.request("/api/ops/conversations/" + old + "/takeover", "POST", {})
        client.get_ndrs.return_value = [two, one]
        self.assertEqual((2, 1), api._run_sync(client))
        current = api.store.latest(awb)
        self.assertNotEqual(old, current["id"])
        self.assertFalse(current["human_owned"])
        self.assertEqual("collect_address", current["state"])
        self.assertEqual("superseded", api.store.get_conversation(old)["state"])
        self.assertEqual(1, len(api.store.list_messages(current["id"])))
        self.assertEqual(1, api.store.list_shipments(query=awb)["total"])
        chat = "/api/chat/conversations/" + old
        self.assertEqual(one["reason_code"], self.request(chat)[1]["shipment"]["ndr_reason"])
        self.assertEqual([], api.agent.process(old, "yes"))
        client.get_ndrs.return_value = [two, {**one, "ndr_id": "late"}]
        self.assertEqual((2, 0), api._run_sync(client))
        client.write_action.return_value = {"success": True}
        with patch.object(api.agent, "tms_factory", return_value=client):
            api.agent.process(old, "STOP")
        client.get_ndrs.return_value = [{**one, "attempt_no": 3, "ndr_id": "three"}]
        self.assertEqual((1, 0), api._run_sync(client))
        self.assertTrue(api.store.latest(awb)["opted_out"])
        client.write_action.assert_called_once()

    def test_unordered_replays_do_not_reopen_an_earlier_batch(self):
        client = Mock()
        client.get_shipment.return_value = {}
        shipment = {"awb": "BATCH", "id": "shipment"}
        client.get_ndrs.return_value = [{"id": key, "shipment": shipment} for key in ("A", "B")]
        self.assertEqual((2, 1), api._run_sync(client))
        client.get_ndrs.return_value.reverse()
        self.assertEqual((2, 0), api._run_sync(client))
        client.get_ndrs.return_value.insert(0, {"id": "C", "shipment": shipment})
        self.assertEqual((3, 1), api._run_sync(client))
        self.assertEqual((3, 0), api._run_sync(client))

    def test_resolved_attempt_stays_in_history_but_leaves_resolved_queue(self):
        event = {"awb": "REOPEN", "attempted_at": "2026-12-24T12:00:00Z", "ndr_reason": "ADDRESS_ISSUE"}
        old, _, _ = api.agent.receive_ndr(event)
        api.store.update_conversation(old, status="resolved", resolution="address_updated",
                                      reminder_due_at=None, collected={"address": "old"})
        resolved = api.store.dashboard()["resolved_shipments"]
        self.assertFalse(api.agent.receive_ndr({**event, "attempted_at": "2026-12-24T17:30:00+05:30"})[2])
        new, _, created = api.agent.receive_ndr({**event, "attempted_at": "2026-12-25T12:00:00Z"})
        self.assertTrue(created)
        self.assertEqual("resolved", api.store.get_conversation(old)["status"])
        self.assertEqual({}, api.store.get_conversation(new)["collected"])
        self.assertEqual(resolved - 1, api.store.dashboard()["resolved_shipments"])
        self.assertNotIn("REOPEN", api.store.refresh_candidates())
        self.assertEqual(0, api.store.list_shipments(query="REOPEN", status="resolved")["total"])

    def test_concurrent_ingestion_and_failed_rollover_are_atomic(self):
        event = {"awb": "RACE", "attempt_no": 1, "ndr_reason": "customer unavailable"}
        with ThreadPoolExecutor(max_workers=4) as workers:
            results = list(workers.map(api.agent.receive_ndr, [event] * 6))
        self.assertEqual(1, sum(created for _, _, created in results))
        self.assertEqual(1, len({cid for cid, _, _ in results}))
        previous = api.store.latest("RACE")
        new = {**event, "attempt_no": 2}
        with patch.object(api.agent, "_reply", side_effect=RuntimeError("interrupted")):
            with self.assertRaises(RuntimeError):
                api.agent.receive_ndr(new)
        self.assertEqual(previous, api.store.latest("RACE"))
        self.assertTrue(api.agent.receive_ndr(new)[2])

    def test_stop_during_takeover_blocks_operator_and_resume(self):
        cid = self.create_conversation("API-3")
        ops = "/api/ops/conversations/" + cid
        chat = "/api/chat/conversations/" + cid + "/messages"
        self.assertEqual(200, self.request(ops + "/takeover", "POST", {})[0])
        self.assertEqual((200, {"messages": []}), self.request(chat, "POST", {"text": "hello"}))
        self.assertEqual(200, self.request(ops + "/messages", "POST", {"text": "How can I help?"})[0])
        self.assertEqual(200, self.request(chat, "POST", {"text": "STOP"})[0])
        for operation in ("/messages", "/resume", "/takeover"):
            self.assertEqual(409, self.request(ops + operation, "POST", {"text": "hello"})[0])
        self.assertEqual((200, {"messages": []}), self.request(chat, "POST", {"text": "hello"}))

    def test_customer_chat_and_dashboard_read_persisted_data(self):
        cid = self.create_conversation("API-2")
        status, result = self.request("/api/chat/conversations/" + cid)
        self.assertEqual(200, status)
        self.assertEqual("API-2", result["shipment"]["awb"])
        self.assertGreaterEqual(len(result["messages"]), 1)
        status, dashboard = self.request("/api/ops/dashboard")
        self.assertEqual(200, status)
        self.assertGreaterEqual(dashboard["total_ndr_shipments"], 1)

    def test_liveness_checks_workers_without_touching_operations_storage(self):
        with patch.object(api, "store") as operations, patch.object(api, "_reminder_thread") as reminders, \
                patch.object(api, "_poll_thread") as poll:
            for workers in ((True, True), (False, True), (True, False)):
                reminders.is_alive.return_value, poll.is_alive.return_value = workers
                status, data = self.request("/api/live", authorization=None)
                if all(workers):
                    self.assertEqual((200, {"status": "ok", "eval_enabled": True}), (status, data))
                else:
                    self.assertEqual(503, status)
            self.assertEqual([], operations.mock_calls)

    def test_operations_cost_requires_known_spend_and_confirmed_delivery(self):
        isolated = api.Store(":memory:")
        self.addCleanup(isolated.close)
        with patch.object(api, "store", isolated):
            def cost(spend):
                with patch.object(api, "settings", replace(api.settings, pilot_cost_inr=spend)):
                    status, dashboard = self.request("/api/ops/dashboard")
                    self.assertEqual(200, status)
                    return dashboard["cost_per_rescue"]

            isolated.upsert_shipment({"awb": "PENDING", "status": "reattempt_scheduled"})
            self.assertIsNone(cost(12.5))
            for number in range(3):
                isolated.upsert_shipment({"awb": f"DONE-{number}", "status": "delivered"})
            self.assertIsNone(cost(None))
            self.assertEqual(0.0, cost(0))
            self.assertEqual(4.17, cost(12.5))

    def test_backend_health_and_fail_closed(self):
        expected = "postgresql" if os.environ.get("TEST_POSTGRES_URL") else "sqlite"
        self.assertEqual(expected, self.request("/api/health")[1]["storage"])
        with patch.object(api.store, "healthy", return_value=False):
            self.assertEqual((503, {"status": "unavailable"}), self.request("/api/health"))
        with self.assertRaises(ValueError):
            api.Store(api.store.path, database_url="mysql://invalid")

    def test_overdue_reminders_recover_once_after_sleep(self):
        stamp = "2001-01-01T00:00:00+00:00"
        cid = self.create_conversation("WAKE-DUE")
        api.store.update_conversation(cid, reminder_due_at=stamp)
        for role in ("operator", "customer"):
            responded = self.create_conversation("WAKE-" + role)
            api.store.update_conversation(responded, reminder_due_at=stamp)
            api.store.add_message(responded, role, "already handled")
        for count in (1, 0):
            with self.subTest(expected=count):
                reopened = api.Store(api.store.path, database_url=api.settings.database_url)
                try:
                    restarted = api.Agent(reopened, api.client_for, api.settings)
                    self.assertEqual(count, restarted.reminder_tick())
                    self.assertNotEqual(stamp, reopened.next_reminder_due())
                finally:
                    reopened.close()
        self.assertEqual(1, sum(m["intent"] == "reminder" for m in api.store.list_messages(cid)))

    def test_reopen_preserves_history_order_and_idempotency(self):
        row = {"awb": "PERSIST", "customer_name": "Kiran", "attempt_no": 1, "ndr_reason": "Address Issue"}
        cid, _, _ = api.agent.receive_ndr(row)
        for text in ("one?", "दो", "மூன்று"):
            api.store.add_message(cid, "customer", text)
        api.store.begin_operation("test-persist", cid, row["awb"], "reschedule", {"slot": "evening"})
        api.store.confirm_operation("test-persist", "reattempt_scheduled")
        reopened = api.Store(api.store.path, database_url=api.settings.database_url)
        self.addCleanup(reopened.close)
        self.assertEqual(cid, reopened.latest("PERSIST")["id"])
        self.assertEqual(1, reopened.list_shipments(query="kiran", reason="address")["total"])
        self.assertIn("PERSIST", reopened.refresh_candidates())
        self.assertIsNotNone(reopened.dashboard()["average_resolution_seconds"])
        messages = reopened.list_messages(cid)
        self.assertEqual(["one?", "दो", "மூன்று"], [r["text"] for r in messages[1:]])
        self.assertNotIn("rowid", messages[0])
        self.assertNotIn("rowid", reopened.latest("PERSIST"))
        self.assertFalse(reopened.begin_operation("test-persist", cid, row["awb"], "reschedule", {})[1])
        reopened.confirm_operation("test-persist", "reattempt_scheduled")
        self.assertEqual(1, sum(e["kind"] == "conversation_resolved" for e in reopened.list_events("PERSIST")))

    def test_independent_connections_serialize_incident_creation(self):
        other = api.Store(api.store.path, database_url=api.settings.database_url)
        self.addCleanup(other.close)
        agents = (api.agent, api.Agent(other, api.client_for, api.settings))
        event = {"awb": "CONCURRENT", "attempt_no": 1}
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(lambda a: a.receive_ndr(event), agents))
        self.assertEqual(1, sum(created for _, _, created in results))
        self.assertEqual(1, len({cid for cid, _, _ in results}))

    def test_voice_filter_and_details_are_operations_only(self):
        cid = self.create_conversation("API-VOICE")
        stamp = "2026-12-25T06:00:00+00:00"
        api.store.update_conversation(cid, reminder_due_at=stamp)
        self.assertTrue(api.store.record_reminder(api.store.get_conversation(cid), stamp, "Reminder",
                                                  ("private-reference", stamp)))
        job = api.store.voice_jobs(stamp)[0]
        self.assertTrue(api.store.claim_voice(job, stamp, "2026-12-24T06:00:00+00:00"))
        job["phase"] = "dispatching"
        api.store.finish_voice(job, "rejected", stamp, http_status=400, code="21219", reason="recipient verification")
        status, queue = self.request("/api/ops/shipments?voice=rejected")
        self.assertEqual(200, status)
        self.assertEqual(["API-VOICE"], [s["awb"] for s in queue["items"]])
        self.assertEqual("rejected", queue["items"][0]["voice_status"])
        self.assertNotIn("private-reference", json.dumps(queue))
        self.assertEqual(0, self.request("/api/ops/shipments?voice=completed")[1]["total"])
        self.assertEqual(1, self.request("/api/ops/dashboard")[1]["voice_counts"]["rejected"])
        detail = self.request("/api/ops/shipments/API-VOICE")[1]
        outcome = next(e for e in detail["timeline"] if e["kind"] == "voice_call_finished")
        self.assertEqual("21219", outcome["details"]["code"])
        public = self.request("/api/chat/conversations/" + cid)[1]
        self.assertNotIn("timeline", public)
        self.assertNotIn("21219", json.dumps(public))


if __name__ == "__main__":
    unittest.main()
