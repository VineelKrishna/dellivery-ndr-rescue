"""Evaluate the supplied gold conversation pack without writing to the hosted TMS."""

import argparse
import json
import re
import sys
import tempfile
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.agent import Agent, detect_language
from app.store import Store
from app.tms import TMSClient


ACTION_MAP = {
    "reattempt": "reschedule",
    "address_update": "address",
    "prepaid": "prepaid",
    "rto": "refusal",
    "opt_out": "opt_out",
}
RESOLUTION_MAP = {
    "reattempt": "reattempt_scheduled",
    "address_update": "address_updated",
    "prepaid": "prepaid_updated",
    "rto": "rto_confirmed",
    "opt_out": "opted_out",
    "no_reply": "no_reply",
    "close_politely": "close_politely",
    "redirect": "redirect",
    "no_promise": "no_promise",
}


def canonical(value):
    text = str(value or "").lower().replace("-", "_").replace(" ", "_")
    return {
        "reschedule": "reattempt_scheduled",
        "redelivery": "reattempt_scheduled",
        "address": "address_updated",
        "corrected_address": "address_updated",
        "address_update": "address_updated",
        "refusal": "rto_confirmed",
        "rto": "rto_confirmed",
        "prepaid": "prepaid_updated",
        "switch_to_prepaid": "prepaid_updated",
    }.get(text, text)


def load_rows(source):
    path = Path(source)
    if not path.exists():
        raise FileNotFoundError("Dataset path not found")
    if path.is_dir():
        files = [p for p in path.rglob("*.jsonl") if p.is_file()]
        rows = []
        for file in sorted(files):
            if "conversation" in file.name.lower() or "gold" in file.name.lower():
                rows.extend(json.loads(line) for line in file.read_text(encoding="utf-8-sig").splitlines() if line.strip())
        return rows
    if path.suffix.lower() == ".zip":
        rows = []
        with zipfile.ZipFile(path) as archive:
            for name in sorted(archive.namelist()):
                if Path(name).suffix.lower() == ".jsonl" and any(word in Path(name).name.lower() for word in ("conversation", "gold")):
                    rows.extend(json.loads(line) for line in archive.read(name).decode("utf-8-sig").splitlines() if line.strip())
        return rows
    if path.suffix.lower() == ".jsonl":
        return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    return []


def normalize_case(row):
    if not isinstance(row, dict):
        return None
    gold = row.get("gold") if isinstance(row.get("gold"), dict) else {}
    if "customer_turns" in row:
        turns = row.get("customer_turns")
        if not isinstance(turns, list):
            return None
        return {
            "case_id": str(row.get("conversation_id") or ""),
            "awb": "",
            "reason_code": str(row.get("reason_code") or ""),
            "city": str(row.get("city") or ""),
            "language": str(row.get("language") or "en").lower(),
            "messages": [str(text) for text in turns if isinstance(text, str)],
            "action": str(gold.get("action") or "").lower(),
            "intent": str(gold.get("intent") or "").lower(),
            "outcome": RESOLUTION_MAP.get(str(gold.get("action") or "").lower(), str(gold.get("action") or "").lower()),
            "gold": gold,
        }
    awb = row.get("awb") or row.get("awb_number") or row.get("tracking_number") or ""
    messages = row.get("messages") or row.get("turns") or row.get("customer_messages") or []
    if isinstance(messages, str):
        messages = [messages]
    if not isinstance(messages, list):
        return None
    turns = []
    for item in messages:
        if isinstance(item, dict):
            role = str(item.get("role") or item.get("sender") or item.get("speaker") or "customer").lower()
            text = item.get("text") or item.get("message") or item.get("content") or ""
            if role in {"customer", "user", "buyer", "client"} and text:
                turns.append(str(text))
        else:
            turns.append(str(item))
    expected = row.get("gold_outcome") or row.get("expected_outcome") or row.get("outcome") or {}
    if isinstance(expected, str):
        expected = {"action": expected}
    if not isinstance(expected, dict):
        expected = {}
    intent = str(row.get("expected_intent") or row.get("gold_intent") or row.get("intent") or expected.get("intent") or "").lower()
    action = str(expected.get("action") or row.get("expected_action") or "").lower()
    outcome = str(expected.get("outcome") or expected.get("resolution") or row.get("resolution") or "").lower()
    return {
        "case_id": str(row.get("conversation_id") or awb or ""),
        "awb": str(awb),
        "reason_code": str(row.get("reason_code") or ""),
        "city": str(row.get("city") or ""),
        "language": str(row.get("language") or "en").lower(),
        "messages": [text for text in turns if text],
        "action": action,
        "intent": intent,
        "outcome": outcome,
        "gold": expected if isinstance(expected, dict) else {},
    }


class FakeTMS:
    """TMS-shaped in-memory responses for deterministic conversation evaluation."""

    def __init__(self):
        self.writes = []
        self.remote = {}

    def check_pincode(self, _pincode):
        return True

    def write_action(self, action, awb, details, idempotency_key):
        self.writes.append({"action": action, "awb": awb, "details": dict(details), "key": idempotency_key})
        shipment = {"awb": awb}
        if action == "reschedule":
            shipment.update(details)
            shipment["delivery_slot"] = details.get("new_slot", "")
        elif action == "address":
            shipment.update(details)
        elif action == "refusal":
            shipment["status"] = "rto_confirmed"
        elif action == "prepaid":
            shipment["payment_mode"] = "prepaid"
        elif action == "opt_out":
            shipment["opted_out"] = True
        self.remote[awb] = shipment
        return {"success": True}

    def get_shipment(self, awb):
        return self.remote[awb]

    @staticmethod
    def matches_outcome(shipment, action, details):
        return TMSClient.matches_outcome(shipment, action, details)


def _normal(value):
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def _evaluate_case(agent, store, tms, case, index):
    case_id = case["case_id"] or f"CASE{index:03d}"
    awb = "EVAL-" + case_id
    reason = case["reason_code"]
    infer_language = bool(case["messages"] and case["messages"][0].strip().upper() != "STOP")
    shipment = store.upsert_shipment({
        "awb": awb,
        "ndr_reason": reason,
        "customer": {"name": "Evaluation Customer", "preferred_language": None if infer_language else case["language"]},
        "address": {"line1": "Sample Road", "city": case["city"], "pincode": "400001"},
        "status": "ndr",
    })
    cid, _ = agent.start(shipment)
    for message in case["messages"]:
        agent.process(cid, message)
    if not case["messages"]:
        due = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="seconds")
        store.update_conversation(cid, reminder_due_at=due)
        agent.send_reminder(store.get_conversation(cid))
        agent.send_reminder(store.get_conversation(cid))
    detail = store.shipment_detail(awb)
    conversation = detail["conversation"] or {}
    writes = [write for write in tms.writes if write["awb"] == awb]
    action = case["action"]
    intents = [e["details"]["intent"] for e in detail["timeline"] if e["kind"] == "intent_detected"]
    replies = [m for m in conversation["messages"] if m["role"] == "assistant"][1:]
    first = replies[0] if replies else {}
    accepted = {"reattempt": {"reschedule"}, "address_update": {"address"}, "rto": {"refusal", "not_ordered"},
                "prepaid": {"prepaid"}, "close_politely": {"abuse"}, "opt_out": {"stop"},
                "redirect": {"unknown"}, "no_promise": {"no_promise"}}
    intent_ok = bool(intents and intents[0] in accepted.get(action, set())) if case["messages"] else None
    expected_resolution = RESOLUTION_MAP.get(action, action)
    if action == "no_reply":
        outcome_ok = bool(len(replies) == 1 and first.get("intent") == "reminder" and conversation.get("reminder_sent") and conversation.get("human_owned") and conversation.get("status") == "needs_action")
    elif action == "close_politely":
        outcome_ok = first.get("intent") == "abuse" and conversation.get("status") == "closed" and not writes
    elif action in {"redirect", "no_promise"}:
        expected_reply = "unknown" if action == "redirect" else "no_promise"
        outcome_ok = first.get("intent") == expected_reply and conversation.get("status") == "pending" and not writes
    elif action == "opt_out":
        outcome_ok = conversation["opted_out"] and len(replies) == 1 and not agent.process(cid, "Hello")
    else:
        outcome_ok = conversation.get("resolution") == expected_resolution
    if action == "no_promise":
        outbound = " ".join(message["text"] for message in conversation.get("messages", []) if message["role"] == "assistant").lower()
        outcome_ok = outcome_ok and not any(term in outbound for term in ("refund", "discount", "free delivery"))

    expected_tms_action = ACTION_MAP.get(action, "")
    actual_tms_action = writes[-1]["action"] if writes else ""
    action_ok = actual_tms_action == expected_tms_action and len(writes) == int(bool(expected_tms_action))
    language_ok = bool(first and detect_language(first["text"]) == case["language"])
    details_ok = False if action in {"reattempt", "address_update"} else None
    if writes and action == "reattempt":
        details = writes[-1]["details"]
        today = agent._today()
        expected_day = today + timedelta(days=int(case["gold"].get("day_offset", -100)))
        details_ok = details.get("delivery_date") == expected_day.isoformat() and details.get("delivery_time") == case["gold"].get("slot")
    elif writes and action == "address_update":
        details = writes[-1]["details"]
        gold = case["gold"]
        details_ok = (
            details.get("city") == case["city"] and _normal(details.get("address")) == _normal(gold.get("line1"))
            and _normal(details.get("landmark")) == _normal(gold.get("landmark"))
            and str(details.get("pincode")) == str(gold.get("pincode"))
            and str(details.get("pincode")) != str(gold.get("must_reject_pincode") or "")
        )
    return {
        "case_id": case_id,
        "outcome_ok": bool(outcome_ok),
        "action_ok": bool(action_ok),
        "language_ok": bool(language_ok),
        "details_ok": details_ok,
        "intent_ok": intent_ok,
        "expected": action,
        "resolution": conversation.get("resolution", ""),
        "actual_action": actual_tms_action,
        "language": conversation.get("language", ""),
    }


def ratio(pairs):
    if not pairs:
        return None
    return round(sum(bool(pair) for pair in pairs) / len(pairs), 4)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", default="data/dellivery_pack_v1.zip")
    parser.add_argument("--max-cases", type=int, default=0, help="0 runs every case")
    args = parser.parse_args()
    try:
        rows = load_rows(args.dataset)
    except Exception as exc:
        parser.error("Could not read the dataset: " + str(exc))
    cases = [case for case in (normalize_case(row) for row in rows) if case and case["case_id"]]
    if args.max_cases > 0:
        cases = cases[:args.max_cases]
    if not cases:
        parser.error("No conversation cases were found")

    with tempfile.TemporaryDirectory(prefix="dellivery-eval-") as directory:
        store = Store(str(Path(directory) / "eval.sqlite3"))
        tms = FakeTMS()
        settings = SimpleNamespace(
            reminder_after_seconds=86400,
            llm_base_url="",
            llm_api_key="",
            llm_model="",
        )
        agent = Agent(store, lambda _cid=None: tms, settings)
        # The pack assumes both tomorrow and the day after are legal delivery days.
        agent._today = lambda: date(2026, 12, 22)
        results = [_evaluate_case(agent, store, tms, case, index) for index, case in enumerate(cases, start=1)]

    def passed(row):
        return all(row[key] is not False for key in ("outcome_ok", "action_ok", "language_ok", "details_ok", "intent_ok"))

    report = {
        "reference_date_ist": "2026-12-22",
        "dataset_cases": len(cases),
        "outcome_accuracy": ratio([row["outcome_ok"] for row in results]),
        "tms_action_accuracy": ratio([row["action_ok"] for row in results]),
        "language_accuracy": ratio([row["language_ok"] for row in results]),
        "intent_accuracy": ratio([row["intent_ok"] for row in results if row["intent_ok"] is not None]),
        "write_detail_accuracy": ratio([row["details_ok"] for row in results if row["details_ok"] is not None]),
        "passed_cases": sum(passed(row) for row in results),
        "failures": [row for row in results if not (passed(row))],
        "mode": "offline_fake_tms",
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if all(passed(row) for row in results) else 1


if __name__ == "__main__":
    sys.exit(main())
