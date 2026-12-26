"""Serve a temporary synthetic phone test without loading .env or live integrations."""
import argparse
import ipaddress
import json
import secrets
import sys
import tempfile
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agent import Agent
from app.store import Store


def serve(host, port, minutes):
    addr = ipaddress.IPv4Address(host)
    if not addr.is_loopback and not any(addr in ipaddress.ip_network(cidr)
            for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("Use loopback or a trusted private LAN address")
    dist = ROOT / "frontend" / "dist"
    assets = {"/assets/" + p.name: p.read_bytes() for p in (dist / "assets").iterdir()
              if p.suffix in {".css", ".js"} and p.is_file() and not p.is_symlink()}
    index = (dist / "index.html").read_text(encoding="utf-8").replace("</body>", """
    <script>
      const watch = new MutationObserver(() => {
        const form = document.querySelector('.access-card');
        if (form) {
          watch.disconnect();
          form.querySelector('p').textContent = 'Phone test with synthetic shipments. Tap Sign in. Do not enter your own token.';
          const field = document.querySelector('#ops-token');
          field.value = 'demo';
          field.readOnly = true;
        }
      });
      watch.observe(document.body, {childList: true, subtree: true});
    </script></body>""").encode()
    with tempfile.TemporaryDirectory() as folder:
        store = Store(str(Path(folder) / "preview.sqlite3"))
        fake = SimpleNamespace(write_action=lambda *a: {"success": True}, check_pincode=lambda p: True)
        config = SimpleNamespace(voice=None, reminder_after_seconds=86400, llm_base_url="")
        agent = Agent(store, lambda cid: fake, config)
        for num, lang in enumerate(("en", "ta", "hinglish", "hi"), 1):
            agent.receive_ndr({"awb": "DEMO-" + str(num), "preferred_language": lang,
                               "customer_name": "Sample " + str(num), "pincode": "560001",
                               "ndr_reason": "CUSTOMER_NOT_REACHABLE", "address": "Demo Road"})
        invitation = "/" + secrets.token_hex(6)
        cookie = secrets.token_hex(18)
        deadline = time.monotonic() + minutes * 60
        seen = set()

        class Preview(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, data, code=200, kind="application/json"):
                body = data if isinstance(data, bytes) else json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def mark(self, name):
                if name not in seen:
                    seen.add(name)
                    print("Preview:", name, flush=True)

            def route(self):
                url = urlsplit(self.path)
                path = url.path
                if time.monotonic() >= deadline:
                    return self.reply({}, 410)
                if path == invitation and self.command == "GET":
                    self.send_response(303)
                    self.send_header("Set-Cookie", f"sample={cookie}; Max-Age={minutes * 60}; Path=/; HttpOnly; SameSite=Lax")
                    self.send_header("Referrer-Policy", "no-referrer")
                    self.send_header("Location", "/")
                    self.end_headers()
                    return
                session = SimpleCookie(self.headers.get("Cookie", "")).get("sample")
                if not session or session.value != cookie:
                    return self.reply({}, 404)
                if self.command == "GET":
                    if path in assets:
                        return self.reply(assets[path], kind="text/css" if path.endswith(".css") else "text/javascript")
                    if path == "/" or path.startswith("/chat/"):
                        self.mark("customer page" if path != "/" else "console page")
                        return self.reply(index, kind="text/html; charset=utf-8")
                    if path == "/api/ops/session":
                        return self.reply({"authorized": True})
                    if path == "/api/ops/dashboard":
                        return self.reply(store.dashboard())
                    if path == "/api/ops/shipments":
                        filters = {k: v[0] for k, v in parse_qs(url.query).items() if k in {"reason","status","resolution","voice","q"}}
                        if filters:
                            self.mark("filtered queue")
                        return self.reply(store.list_shipments(query=filters.pop("q", ""), **filters))
                    if path.startswith("/api/ops/shipments/"):
                        self.mark("shipment opened")
                        return self.reply(store.shipment_detail(path.split("/")[-1]))
                    if path.startswith("/api/chat/conversations/"):
                        c = store.get_conversation(path.split("/")[-1])
                        if c:
                            return self.reply({"conversation_id": c["id"], "status": c["status"],
                                "language": c["language"], "human_owned": False, "messages": store.list_messages(c["id"]),
                                "shipment": {"awb": c["awb"], "ndr_reason": store.conversation_reason(c)}})
                if self.command == "POST" and path.startswith("/api/chat/conversations/") and path.endswith("/messages"):
                    cid = path.split("/")[-2]
                    length = int(self.headers.get("Content-Length", "0"))
                    if store.get_conversation(cid) and 0 < length <= 8192:
                        text = json.loads(self.rfile.read(length))["text"]
                        replies = agent.process(cid, text)
                        self.mark("customer message with reply" if replies else "customer message")
                        return self.reply({"messages": replies})
                return self.reply({"error": "Unavailable in phone preview"}, 404)

            def do_GET(self):
                try:
                    self.route()
                except (ValueError, TypeError, KeyError):
                    self.reply({"error": "Invalid demo request"}, 400)
            do_POST = do_GET

        with ThreadingHTTPServer((host, port), Preview) as server:
            print(f"http://{host}:{server.server_port}{invitation}", flush=True)
            print("Temporary demo only. Expires in", minutes, "minutes.", flush=True)
            server.timeout = 1
            while time.monotonic() < deadline:
                server.handle_request()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--minutes", type=int, choices=range(1,16), default=15)
    args = parser.parse_args()
    serve(args.host, args.port, args.minutes)
