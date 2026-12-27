"""Smoke-test an evaluator deployment. Only --sandbox creates a new, isolated test shipment."""
import argparse
import json
import re
import sys
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
SANDBOX = "https://d2fx6o52qv8n2b.cloudfront.net"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(url, body=None, expected=200, token="", html=False):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = json.dumps(body).encode() if body is not None else None
    req = Request(url, data=data, headers=headers)
    method = req.get_method()
    accepted = expected if isinstance(expected, tuple) else (expected,)
    # Never log the request URL, error body or exception text. Sandbox checks
    # carry a temporary key and a conversation identifier.
    try:
        try:
            response = build_opener(NoRedirect()).open(req, timeout=120)
        except HTTPError as error:
            response = error  # Auth and validation checks expect some 4xx responses.
        with response:
            status = response.status
            if status not in accepted:
                raise SystemExit(f"{method} failed with HTTP {status}, expected {expected}")
            raw = response.read()
    except (OSError, HTTPException) as exc:
        raise SystemExit(f"{method} request failed ({type(exc).__name__})") from None
    try:
        if html:
            return raw.decode()
        result = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        kind = "UTF-8 text" if html else "JSON"
        raise SystemExit(f"{method} returned HTTP {status} with invalid {kind}") from None
    if not isinstance(result, dict):
        raise SystemExit(f"{method} returned HTTP {status}, expected a JSON object")
    return result


def check(base, sandbox=False, light=False):
    origin = urlsplit(base)
    local = origin.hostname in {"localhost", "127.0.0.1", "::1"}
    if (not origin.hostname or origin.username or origin.password or origin.path or origin.query or origin.fragment
            or not (origin.scheme == "https" or (local and origin.scheme == "http"))):
        raise SystemExit("Use an HTTPS deployment origin or a loopback test address.")
    started = time.monotonic()
    live = request(base + "/api/live")
    elapsed = time.monotonic() - started
    if live.get("status") != "ok" or live.get("eval_enabled") is not True:
        raise SystemExit("Workers must be running with evaluation enabled.")
    print(f"Workers and evaluator enabled. First response took {elapsed:.2f}s.", flush=True)
    if elapsed > 10:
        print("::warning::Slow first response. Check for a Render cold start.")
    if not light:
        health = request(base + "/api/health")
        if health.get("status") != "ok" or health.get("eval_enabled") is not True:
            raise SystemExit("The service must be healthy with evaluation enabled.")
        print(f"Storage check passed ({health.get('storage')}).", flush=True)
    for page in ("/", "/demo"):
        if 'id="root"' not in request(base + page, html=True):
            raise SystemExit(f"Missing console entry point at {page}")
    request(base + "/api/ops/dashboard", expected=401)
    start = base + "/api/eval/conversations"
    request(start, {}, expected=400)
    request(start + "/missing/messages", {"text": "hello"}, expected=404)
    print("Console, demo, access control and evaluation route checks passed.", flush=True)
    if local and not light:
        sys.path.insert(0, str(ROOT))
        from app.config import settings
        if settings.ops_api_token:
            request(base + "/api/ops/dashboard", token=settings.ops_api_token)
            print("Local operations login passed.", flush=True)
    if not sandbox:
        return
    # The only credential sent to the remote deployment is generated for this run.
    sys.path.insert(0, str(ROOT))
    from app.config import settings
    from app.tms import TMSClient
    from dataclasses import replace
    key = request(SANDBOX + "/v1/sandbox/tenants", {"name": "Isolated deployment check"},
                  expected=(200, 201))["api_key"]
    client = TMSClient(replace(settings, tms_base_url=SANDBOX, tms_api_key="", voice=None), key)
    awb = client.create_sandbox_ndr("CUSTOMER_NOT_REACHABLE", "en")["awb"]
    opened = request(start, {"awb": awb, "tms_api_key": key})
    cid = opened.get("conversation_id", "")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", cid) or not opened["messages"][0]["text"]:
        raise SystemExit("Unexpected conversation start response")
    endpoint = start + "/" + cid + "/messages"
    reply = request(endpoint, {"text": "STOP"})
    if not reply["messages"][0]["text"] or request(endpoint, {"text": "STOP"}) != {"messages": []}:
        raise SystemExit("Unexpected opt-out or replay response")
    if not client.matches_outcome(client.get_shipment(awb), "opt_out", {}):
        raise SystemExit("TMS opt-out verification failed")
    print("Both evaluator POSTs, STOP replay and sandbox write-back passed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--sandbox", action="store_true", help="Create a disposable sandbox tenant and NDR")
    mode.add_argument("--light", action="store_true", help="Skip storage and local login for frequent checks")
    args = parser.parse_args()
    check(args.origin.rstrip("/"), args.sandbox, args.light)
