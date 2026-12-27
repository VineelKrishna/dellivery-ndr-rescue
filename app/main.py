import json
import logging
import os
import re
import secrets
import threading
import hashlib
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from app.agent import Agent, reminder_loop
from app import reviewer_demo
from app.config import settings
from app.incidents import incident_id, merge_case, older_than
from app.logging_setup import configure_logging
from app.sandbox import SandboxRegistry
from app.store import Store
from app.tms import TMSClient, TMSUnavailable, TMSRequestError


logger = logging.getLogger("dellivery")
store = Store(settings.database_path, database_url=settings.database_url)


class EvaluationRegistry:
    """Route evaluator sessions only to the tenant that opened them."""

    def __init__(self, config):
        self.config = replace(config, voice=None, tms_api_key="", ndr_poll_interval_seconds=0, database_url="")
        self._tenants = {}
        self._sessions = {}
        self._lock = threading.Lock()

    def start(self, awb, key):
        client = TMSClient(self.config, key)
        # Authenticate against the TMS before allocating any local database.
        shipment = _shipment_from_tms(client.get_case(awb), awb)
        if str(shipment["awb"]).casefold() != awb.casefold():
            raise TMSUnavailable("Shipment mismatch")
        scope = hashlib.sha256((self.config.tms_base_url + "\0" + key).encode()).hexdigest()
        with self._lock:
            tenant = self._tenants.get(scope)
            if tenant is None:
                path = Path(str(self.config.database_path) + ".eval") / (scope + ".sqlite3")
                tenant = Agent(Store(str(path)), lambda _cid: client, self.config)
                self._tenants[scope] = tenant
        with tenant.store.guard(shipment["awb"]):
            tenant.recover(shipment["awb"])
            cid, messages, _ = tenant.receive_ndr(shipment)
            with self._lock:
                self._sessions[cid] = tenant
        return cid, messages

    def session(self, cid):
        with self._lock:
            tenant = self._sessions.get(cid)
        if tenant is None:
            raise KeyError("Evaluation session unavailable. Start the conversation with the evaluator key.")
        return tenant

    def active_agents(self):
        with self._lock:
            return tuple(self._tenants.values())


def client_for(cid: str | None = None):
    return TMSClient(settings)


agent = Agent(store, client_for, settings)
evaluations = EvaluationRegistry(settings)
sandboxes = SandboxRegistry()
_stop = threading.Event()
_reminder_thread = threading.Thread(target=reminder_loop, args=(agent, _stop, evaluations.active_agents), daemon=True)
_sync_lock = threading.Lock()


def _sanitize_reason(value):
    return str(value or "unknown").strip()[:120]


def _shipment_from_tms(value, awb):
    shipment = dict(value)
    shipment.setdefault("awb", awb)
    customer = shipment.get("customer") if isinstance(shipment.get("customer"), dict) else {}
    address = shipment.get("address") if isinstance(shipment.get("address"), dict) else {}
    shipment["customer_name"] = shipment.get("customer_name") or customer.get("name") or ""
    shipment["phone"] = shipment.get("phone") or customer.get("phone") or ""
    shipment["preferred_language"] = shipment.get("preferred_language") or customer.get("preferred_language") or ""
    shipment["city"] = shipment.get("city") or address.get("city") or ""
    shipment["pincode"] = shipment.get("pincode") or address.get("pincode") or ""
    shipment["landmark"] = shipment.get("landmark") or address.get("landmark") or ""
    shipment["ndr_reason"] = _sanitize_reason(
        shipment.get("ndr_reason") or shipment.get("failure_reason") or shipment.get("reason_code") or shipment.get("reason")
    )
    return shipment


def _sync_ndrs(client):
    if not _sync_lock.acquire(blocking=False):
        raise TMSUnavailable("TMS sync is already in progress")
    try:
        return _run_sync(client)
    finally:
        _sync_lock.release()


def _run_sync(client):
    return _sync_into(client, agent)


def _sync_into(client, agent):
    store = agent.store
    ndrs = client.get_ndrs()
    started = 0
    latest = {}
    batch_ids = {}
    seen = store.known_incidents()
    for event in ndrs:
        nested = merge_case(event, event["shipment"]) if isinstance(event.get("shipment"), dict) else event
        awb = str(nested.get("awb") or nested.get("tracking_number") or nested.get("shipment_id") or "").strip()
        if not awb:
            continue
        shipment = _shipment_from_tms(nested, awb)
        shipment["awb"] = awb
        source = incident_id(shipment)
        if (awb, source) in seen and not shipment.get("opted_out"):
            continue
        batch_ids.setdefault(awb, set()).add(source)
        if awb not in latest or shipment.get("opted_out") or (
                not latest[awb].get("opted_out") and not older_than(shipment, latest[awb])):
            latest[awb] = shipment
    for awb, shipment in latest.items():
        try:
            _, _, created = agent.receive_ndr(shipment, batch_ids=batch_ids[awb])
            started += int(created)
        except TMSUnavailable:
            logger.warning({"event": "ndr_deferred_pending_write"})
    for awb in store.refresh_candidates():
        try:
            remote = client.get_shipment(awb)
            with store.guard(awb):
                saved = store.get_shipment(awb)
                store.upsert_shipment({**json.loads(saved["raw_json"]), **remote,
                                       "ndr_reason": saved["reason"]})
                if remote.get("opted_out"):
                    agent.start(store.get_shipment(awb))
                if remote.get("status") and saved["status"] != remote["status"]:
                    store.add_event(awb, "shipment_status_changed", {"status": remote["status"]})
        except (TMSRequestError, TMSUnavailable):
            logger.warning({"event": "shipment_refresh_failed"})
    return len(ndrs), started


def _ndr_poll_loop(stop_event):
    while not stop_event.is_set():
        if settings.tms_api_key and settings.ndr_poll_interval_seconds:
            try:
                fetched, started = _sync_ndrs(client_for())
                logger.info({"event": "tms_poll_complete", "count": fetched, "conversations_started": started})
            except Exception:
                logger.warning({"event": "tms_poll_failed"})
        interval = settings.ndr_poll_interval_seconds or 60
        if stop_event.wait(interval):
            return


_poll_thread = threading.Thread(target=_ndr_poll_loop, args=(_stop,), daemon=True)



class Handler(BaseHTTPRequestHandler):
    server_version = "DelliveryRescue/1.0"
    MAX_BODY = 64 * 1024

    def log_message(self, fmt, *args):
        # Paths may contain shipment IDs. Keep access logs free of identifiers and payloads.
        logger.info({"event": "http_request", "status": self.command_status if hasattr(self, "command_status") else 0})

    def _send(self, status, value, content_type="application/json; charset=utf-8"):
        self.command_status = status
        payload = value if isinstance(value, bytes) else (
            json.dumps(value, ensure_ascii=False, default=str).encode("utf-8") if content_type.startswith("application/json") else str(value).encode("utf-8")
        )
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store" if content_type.startswith("application/json") else "no-cache")
        self.send_header("Referrer-Policy", "same-origin")
        self.end_headers()
        self.wfile.write(payload)

    def _body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("Invalid Content-Length")
        if length < 0 or length > self.MAX_BODY:
            raise ValueError("Request body too large")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            result = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("Request body must be valid JSON")
        if not isinstance(result, dict):
            raise ValueError("Request body must be a JSON object")
        return result

    def _ops_auth(self):
        expected = settings.ops_api_token
        scheme, _, token = self.headers.get("Authorization", "").partition(" ")
        if scheme.lower() == "bearer":
            supplied = token.encode()
            if expected and secrets.compare_digest(supplied, expected.encode()):
                return "operator"
            reviewer = settings.reviewer_api_token
            if reviewer and secrets.compare_digest(supplied, reviewer.encode()):
                return "reviewer"
        raise PermissionError("Access token is invalid or not configured")

    def _static(self, path):
        root = Path(os.getenv("STATIC_DIR", str(Path(__file__).resolve().parent.parent / "frontend" / "dist"))).resolve()
        if not root.exists():
            return self._send(503, "<!doctype html><title>Build the console</title><p>Run npm install and npm run build in frontend/.</p>", "text/html; charset=utf-8")
        decoded = unquote(path.lstrip("/"))
        candidate = (root / decoded).resolve() if decoded else root / "index.html"
        if root not in candidate.parents and candidate != root:
            return self._send(404, "Not found", "text/plain; charset=utf-8")
        if not candidate.is_file():
            candidate = root / "index.html"
        if not candidate.is_file():
            return self._send(404, "Not found", "text/plain; charset=utf-8")
        content_type = {
            ".html": "text/html; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".woff2": "font/woff2",
        }.get(candidate.suffix.lower(), "application/octet-stream")
        return self._send(200, candidate.read_bytes(), content_type)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", os.getenv("CORS_ORIGIN", "http://localhost:5173"))
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def _demo_get(self, resource, query):
        """Serve only built-in samples. Never fall through to operations lookups."""
        if resource == "dashboard":
            return self._send(200, reviewer_demo.dashboard())
        if resource == "shipments":
            params = parse_qs(query)
            page = params.get("page", ["1"])[0]
            if not re.fullmatch(r"[1-9][0-9]{0,5}", page):
                return self._send(400, {"error": "Invalid page"})
            return self._send(200, reviewer_demo.list_shipments(
                offset=(int(page) - 1) * 50,
                voice=params.get("voice", [""])[0],
                resolution=params.get("resolution", [""])[0],
                reason=params.get("reason", [""])[0],
                status=params.get("status", [""])[0],
            ))
        match = re.fullmatch(r"shipments/(DEMO-[0-9]{4})", resource)
        if match:
            result = reviewer_demo.shipment_detail(match.group(1))
            return self._send(200 if result else 404, result or {"error": "Shipment not found"})
        return self._send(403, {"error": "Reviewer access is read-only"})

    def _sandbox(self, parsed, body=None):
        """Select a disposable workspace before dispatch. Never enter live routes."""
        path = "/api/" + parsed.path.removeprefix("/api/sandbox/")
        if body is not None and path == "/api/session":
            if self.headers.get_content_type() != "application/json":
                return self._send(415, {"error": "JSON required"})
            token = sandboxes.start()
            if token is None:
                return self._send(429, {"error": "Sandbox busy. Try again in 10 seconds."})
            return self._send(201, {"token": token})
        scheme, _, token = self.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise PermissionError("A sandbox session is required")
        if body is not None and path == "/api/end":
            sandboxes.end(token)
            return self._send(200, {"ok": True})
        with sandboxes.use(token) as workspace:
            if body is None:
                response = self._workspace_get(path, parsed.query, workspace.store, workspace.sample_cost, None)
            elif workspace.writes_left <= 0:
                response = (429, {"error": "Demo limit reached. Reset the sandbox to continue."})
            else:
                workspace.writes_left -= 1
                if path == "/api/ops/sync":
                    fetched, started = _sync_into(workspace.tms, workspace.agent)
                    response = (200, {"fetched": fetched, "conversations_started": started})
                else:
                    response = self._workspace_post(path, body, workspace.agent)
        if response is None:
            return self._send(404, {"error": "Unknown sandbox route"})
        return self._send(*response)

    @staticmethod
    def _workspace_get(path, query, store, pilot_cost, chat_origin):
        chat_match = re.fullmatch(r"/api/chat/conversations/([^/]+)", path)
        if chat_match:
            conversation = store.get_conversation(unquote(chat_match.group(1)))
            if not conversation:
                return (404, {"error": "Conversation not found"})
            return (200, {
                "conversation_id": conversation["id"],
                "language": conversation["language"],
                "status": conversation["status"],
                "human_owned": conversation["human_owned"],
                "messages": store.list_messages(conversation["id"]),
                "shipment": {"awb": conversation["awb"], "ndr_reason": store.conversation_reason(conversation)},
            })
        if path == "/api/ops/dashboard":
            return (200, store.dashboard(pilot_cost))
        if path == "/api/ops/shipments":
            params = parse_qs(query)
            page = params.get("page", ["1"])[0]
            if not re.fullmatch(r"[1-9][0-9]{0,5}", page):
                return (400, {"error": "Invalid page"})
            rows = store.list_shipments(
                offset=(int(page) - 1) * 50,
                voice=params.get("voice", [""])[0],
                resolution=params.get("resolution", [""])[0],
                query=(params.get("q") or [""])[0],
                reason=(params.get("reason") or [""])[0],
                status=(params.get("status") or [""])[0],
            )
            return (200, rows)
        match = re.fullmatch(r"/api/ops/shipments/([^/]+)", path)
        if match:
            awb = unquote(match.group(1))
            result = store.shipment_detail(awb)
            if result and chat_origin is not None:
                result["chat_origin"] = chat_origin
            return (200 if result else 404, result or {"error": "Shipment not found"})

    @staticmethod
    def _workspace_post(path, body, agent):
        store = agent.store
        match = re.fullmatch(r"/api/chat/conversations/([^/]+)/messages", path)
        if match:
            text = body.get("text")
            if not isinstance(text, str) or len(text) > 4000:
                return (400, {"error": "text is required and must be at most 4000 characters"})
            replies = agent.process(unquote(match.group(1)), text)
            return (200, {"messages": replies})
        match = re.fullmatch(r"/api/ops/conversations/([^/]+)/(takeover|resume)", path)
        if match:
            cid, operation = unquote(match.group(1)), match.group(2)
            conversation = store.get_conversation(cid)
            if not conversation:
                return (404, {"error": "Conversation not found"})
            with store.guard(conversation["awb"]):
                conversation = store.get_conversation(cid)
                if conversation["opted_out"] or conversation["status"] in {"resolved", "closed"}:
                    return (409, {"error": "This conversation is complete"})
                if operation == "resume" and store.has_uncertain_write(conversation["awb"]):
                    agent.recover(conversation["awb"])
                    if store.has_uncertain_write(conversation["awb"]):
                        return (409, {"error": "Check the outstanding TMS action before resuming"})
                    if store.get_conversation(cid)["status"] == "resolved":
                        return (200, {"conversation_id": cid, "human_owned": False, "resolved": True})
                human = operation == "takeover"
                store.update_conversation(cid, human_owned=human, status="needs_action" if human else "pending",
                                          reminder_due_at=None)
                store.add_event(conversation["awb"], "human_takeover" if human else "human_handoff", {}, cid)
                return (200, {"conversation_id": cid, "human_owned": human})
        match = re.fullmatch(r"/api/ops/conversations/([^/]+)/messages", path)
        if match:
            cid = unquote(match.group(1))
            conversation = store.get_conversation(cid)
            text = body.get("text")
            if not conversation:
                return (404, {"error": "Conversation not found"})
            with store.guard(conversation["awb"]):
                conversation = store.get_conversation(cid)
                if conversation["opted_out"] or not conversation["human_owned"]:
                    return (409, {"error": "Take over the conversation before replying"})
                if not isinstance(text, str) or not text.strip() or len(text) > 4000:
                    return (400, {"error": "A message of at most 4000 characters is required"})
                store.add_message(cid, "operator", text.strip(), "human_reply")
                store.add_event(conversation["awb"], "message_sent", {"actor": "operator"}, cid)
                return (200, {"ok": True})
        return (404, {"error": "Route not found"})

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/live":
                # Frequent platform probes should not activate idle PostgreSQL.
                if not _reminder_thread.is_alive() or not _poll_thread.is_alive():
                    return self._send(503, {"status": "unavailable"})
                return self._send(200, {"status": "ok", "eval_enabled": settings.eval_enabled})
            if path == "/api/health":
                if not store.healthy():
                    return self._send(503, {"status": "unavailable"})
                return self._send(200, {"status": "ok", "eval_enabled": settings.eval_enabled,
                                        "storage": store.backend})
            if path.startswith("/api/sandbox/"):
                return self._sandbox(parsed)
            if path.startswith("/api/demo/"):
                return self._demo_get(path.removeprefix("/api/demo/"), parsed.query)
            role = self._ops_auth() if path.startswith("/api/ops/") else ""
            if path == "/api/ops/session":
                session = {"authorized": True}
                if role == "reviewer":
                    session["role"] = "reviewer"
                return self._send(200, session)
            if role == "reviewer":
                return self._demo_get(path.removeprefix("/api/ops/"), parsed.query)
            result = self._workspace_get(path, parsed.query, store, settings.pilot_cost_inr, settings.public_chat_base_url)
            if result is not None:
                return self._send(*result)
            return self._static(path)
        except PermissionError as exc:
            return self._send(401, {"error": str(exc)})
        except Exception:
            logger.error({"event": "request_failed", "route": "GET"})
            return self._send(500, {"error": "Request failed"})

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            if path.startswith("/api/sandbox/"):
                return self._sandbox(urlparse(self.path), self._body())
            if path.startswith("/api/demo/"):
                return self._send(403, {"error": "Reviewer access is read-only"})
            if path.startswith("/api/ops/"):
                role = self._ops_auth()
                if role == "reviewer":
                    return self._send(403, {"error": "Reviewer access is read-only"})
            body = self._body()
            if path == "/api/eval/conversations":
                if not settings.eval_enabled:
                    return self._send(404, {"error": "Evaluation endpoints are disabled"})
                awb, key = body.get("awb"), body.get("tms_api_key")
                if not isinstance(awb, str) or not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", awb) or not re.fullmatch(r"[!-~]{1,500}", key):
                    return self._send(400, {"error": "Invalid AWB or key"})
                cid, messages = evaluations.start(awb, key)
                return self._send(200, {"conversation_id": cid, "messages": messages})
            match = re.fullmatch(r"/api/eval/conversations/([^/]+)/messages", path)
            if match:
                if not settings.eval_enabled:
                    return self._send(404, {"error": "Evaluation endpoints are disabled"})
                text = body.get("text")
                if not isinstance(text, str) or len(text) > 4000:
                    return self._send(400, {"error": "text is required and must be at most 4000 characters"})
                cid = unquote(match.group(1))
                replies = evaluations.session(cid).process(cid, text)
                return self._send(200, {"messages": replies})
            if path == "/api/ops/sync":
                fetched, started = _sync_ndrs(client_for())
                logger.info({"event": "tms_sync_complete", "count": fetched, "conversations_started": started})
                return self._send(200, {"fetched": fetched, "conversations_started": started})
            return self._send(*self._workspace_post(path, body, agent))
        except PermissionError as exc:
            return self._send(401, {"error": str(exc)})
        except KeyError as exc:
            return self._send(404, {"error": str(exc).strip("'")})
        except ValueError as exc:
            return self._send(400, {"error": str(exc)})
        except TMSRequestError as exc:
            logger.warning({"event": "tms_error", "code": exc.code})
            return self._send(502, {"error": "TMS request failed", "code": exc.code})
        except TMSUnavailable as exc:
            logger.warning({"event": "tms_unavailable"})
            return self._send(503, {"error": str(exc)})
        except Exception:
            logger.error({"event": "request_failed", "route": "POST"})
            return self._send(502 if path.startswith("/api/eval/") or path == "/api/ops/sync" else 500, {"error": "External operation failed"})


def main():
    configure_logging(logger, settings.log_file, settings.log_level)
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "8000"))
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    agent.recover()
    _reminder_thread.start()
    threading.Thread(target=agent.voice.run, args=(_stop,), daemon=True, name="voice-fallback").start()
    _poll_thread.start()
    logger.info({"event": "server_started", "host": host, "port": server.server_port, "eval_enabled": settings.eval_enabled})
    local_host = "127.0.0.1" if server.server_address[0] == "0.0.0.0" else host
    try:
        print(f"Dellivery is running at http://{local_host}:{server.server_port}  "
              f"(storage: {store.backend}, Ctrl+C to stop)", flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        _stop.set()
        server.server_close()
        store.close()


if __name__ == "__main__":
    main()
