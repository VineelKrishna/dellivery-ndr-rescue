"""Exercise the real evaluation API on five newly created sandbox shipments."""
import json
import os
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
SANDBOX = "https://d2fx6o52qv8n2b.cloudfront.net"


def post(url, body):
    request = Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=120) as response:
        return json.load(response)


def verify():
    with tempfile.TemporaryDirectory() as folder:
        os.environ.update(DATABASE_URL="", DATABASE_PATH=str(Path(folder) / "check.sqlite3"), EVAL_ENABLED="true",
                          TMS_BASE_URL=SANDBOX, NDR_POLL_INTERVAL_SECONDS="0", LLM_API_KEY="")
        from app import main
        key = "" if "--isolated-tenant" in sys.argv else main.settings.tms_api_key
        if not key:
            if "--isolated-tenant" not in sys.argv:
                raise SystemExit("Set TMS_API_KEY or pass --isolated-tenant to create a sandbox tenant.")
            key = post(SANDBOX + "/v1/sandbox/tenants", {"name": "NDR integration check"})["api_key"]
        client = main.TMSClient(main.settings, key)
        day = datetime.now(timezone(timedelta(hours=5, minutes=30))).date() + timedelta(days=1)
        if day.weekday() == 6:
            day += timedelta(days=1)
        cases = [
            ("CUSTOMER_NOT_REACHABLE", "en", [f"{day} morning"], "reschedule",
             {"delivery_date": str(day), "delivery_time": "morning"}),
            ("ADDRESS_ISSUE", "hinglish", ["Address galat hai. Flat 21, Demo Road, near Metro, city: Bengaluru, pincode 560038"],
             "address", {"address": "Flat 21, Demo Road", "landmark": "Metro", "city": "Bengaluru", "pincode": "560038"}),
            ("COD_NOT_READY", "hi", ["हाँ"], "prepaid", {}),
            ("CUSTOMER_REFUSED", "ta", ["ஆம்"], "refusal", {}),
            ("FUTURE_DELIVERY_REQUESTED", "en", ["STOP"], "opt_out", {}),
        ]
        with ThreadingHTTPServer(("127.0.0.1", 0), main.Handler) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{server.server_port}/api/eval/conversations"
            try:
                for reason, lang, turns, action, target in cases:
                    awb = client.create_sandbox_ndr(reason, lang)["awb"]
                    initial = post(base, {"awb": awb, "tms_api_key": key})
                    assert set(initial) == {"conversation_id", "messages"} and initial["messages"][0]["text"]
                    cid = initial["conversation_id"]
                    evaluation_store = main.evaluations.session(cid).store
                    assert evaluation_store.get_conversation(cid)["language"] == lang, action
                    assert evaluation_store.get_shipment(awb)["reason"] == reason, action
                    assert main.store.get_conversation(cid) is None, action
                    endpoint = base + "/" + cid + "/messages"
                    for turn in turns:
                        reply = post(endpoint, {"text": turn})
                        assert set(reply) == {"messages"} and reply["messages"][0]["text"]
                    if action in {"opt_out", "reschedule"}:
                        assert post(endpoint, {"text": turns[0]}) == {"messages": []}
                    final = client.get_shipment(awb)
                    assert client.matches_outcome(final, action, target), (action, final.get("status"))
                    if action == "reschedule":
                        assert sum(e["event"] == "REATTEMPT_SCHEDULED" for e in final["timeline"]) == 1
                    print(action, "verified", flush=True)
            finally:
                server.shutdown()


if __name__ == "__main__":
    verify()
