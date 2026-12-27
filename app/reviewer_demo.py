"""Isolated, synthetic read-only data shown to reviewer accounts."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone


def _time_ago(minutes=0, days=0):
    value = datetime.now(timezone.utc) - timedelta(minutes=minutes, days=days)
    return value.isoformat(timespec="seconds")


def _event(awb, conversation_id, kind, details, minutes):
    return {
        "id": f"{awb}-EVENT-{kind}",
        "awb": awb,
        "conversation_id": conversation_id,
        "kind": kind,
        "details": details,
        "created_at": _time_ago(minutes=minutes),
    }


def _conversation(awb, language, status, resolution, messages, events, *, human_owned=False):
    cid = "DEMO-CHAT-" + awb[-4:]
    return {
        "id": cid,
        "awb": awb,
        "language": language,
        "state": "closed" if status == "resolved" else "needs_human" if human_owned else "collect_slot",
        "status": status,
        "resolution": resolution or "",
        "human_owned": human_owned,
        "opted_out": False,
        "collected": {},
        "messages": [
            {
                "id": f"{cid}-MSG-{index + 1}",
                "conversation_id": cid,
                "role": role,
                "text": text,
                "intent": intent,
                "created_at": _time_ago(minutes=minutes),
            }
            for index, (role, text, intent, minutes) in enumerate(messages)
        ],
        "timeline": [
            _event(awb, cid, kind, details, minutes)
            for kind, details, minutes in events
        ],
    }


def _record(awb, reason, status, conversation_status, resolution="", voice_status=None):
    return {
        "awb": "DEMO-" + awb,
        "reason": reason,
        "customer_name": "Sample customer",
        "phone": "",
        "address": "",
        "city": "",
        "landmark": "",
        "pincode": "",
        "status": status,
        "conversation_status": conversation_status,
        "resolution": resolution or None,
        "voice_status": voice_status,
        "conversation_id": "DEMO-CHAT-" + awb,
    }


_records = [
    _record("1001", "NOT_REACHABLE", "ndr", "pending"),
    _record("1002", "ADDRESS_ISSUE", "ndr", "needs_action"),
    _record("1003", "FUTURE_DELIVERY", "delivered", "resolved", "reattempt_scheduled", "completed"),
    _record("1004", "REFUSED", "rto", "resolved", "rto_confirmed"),
]

_details = {
    "DEMO-1001": {
        "conversation": _conversation(
            "DEMO-1001", "en", "pending", "",
            [
                ("assistant", "We could not complete your delivery. What time works for another attempt?", "conversation_started", 24),
                ("customer", "I can receive it tomorrow afternoon.", "reschedule", 20),
                ("assistant", "Thanks. I will check the available delivery slot.", "reschedule", 19),
            ],
            [
                ("ndr_received", {"reason": "NOT_REACHABLE"}, 30),
                ("conversation_started", {"language": "en"}, 24),
                ("message_sent", {"actor": "agent"}, 24),
                ("message_received", {}, 20),
            ],
        ),
        "timeline": None,
    },
    "DEMO-1002": {
        "conversation": _conversation(
            "DEMO-1002", "en", "needs_action", "",
            [
                ("assistant", "The delivery address needs a correction. Please share the corrected details.", "conversation_started", 90),
                ("customer", "The building entrance note is missing.", "address", 85),
                ("assistant", "This sample is waiting for an operator to review the address.", "human_takeover_needed", 80),
            ],
            [
                ("ndr_received", {"reason": "ADDRESS_ISSUE"}, 100),
                ("conversation_started", {"language": "en"}, 90),
                ("message_sent", {"actor": "agent"}, 90),
                ("human_takeover_needed", {"reason": "sample_review"}, 80),
            ],
            human_owned=True,
        ),
        "timeline": None,
    },
    "DEMO-1003": {
        "conversation": _conversation(
            "DEMO-1003", "en", "resolved", "reattempt_scheduled",
            [
                ("assistant", "Would an evening delivery attempt work for you?", "conversation_started", 600),
                ("customer", "Yes, Friday evening works.", "reschedule", 590),
                ("assistant", "Your delivery re-attempt is scheduled. This is sample data.", "reschedule", 580),
            ],
            [
                ("ndr_received", {"reason": "FUTURE_DELIVERY"}, 620),
                ("message_sent", {"actor": "agent"}, 600),
                ("tms_operation_attempted", {"action": "reschedule"}, 585),
                ("tms_operation_confirmed", {"action": "reschedule"}, 580),
                ("voice_call_finished", {"status": "completed", "language": "en"}, 500),
            ],
        ),
        "timeline": None,
    },
    "DEMO-1004": {
        "conversation": _conversation(
            "DEMO-1004", "en", "resolved", "rto_confirmed",
            [
                ("assistant", "The shipment was marked as refused. Would you like the team to record a return?", "conversation_started", 1500),
                ("customer", "Yes, please return it.", "refusal", 1490),
                ("assistant", "The sample return request was recorded.", "refusal", 1480),
            ],
            [
                ("ndr_received", {"reason": "REFUSED"}, 1520),
                ("message_sent", {"actor": "agent"}, 1500),
                ("tms_operation_attempted", {"action": "refusal"}, 1485),
                ("tms_operation_confirmed", {"action": "refusal"}, 1480),
            ],
        ),
        "timeline": None,
    },
}


def dashboard():
    return {
        "voice_counts": {"completed": 1},
        "rescued_count": 1,
        "cost_per_rescue": None,
        "total_ndr_shipments": 4,
        "customers_contacted": 4,
        "resolved_shipments": 2,
        "rescued_percentage": 25.0,
        "average_resolution_seconds": 2400,
        "pending_conversations": 2,
        "rto_count": 1,
    }


def list_shipments(*, offset=0, limit=50, reason="", status="", resolution="", voice=""):
    items = _records
    if reason:
        items = [item for item in items if reason.lower() in item["reason"].lower()]
    if status:
        items = [item for item in items if item["conversation_status"] == status]
    if resolution:
        items = [item for item in items if item["resolution"] == resolution]
    if voice == "any":
        items = [item for item in items if item["voice_status"]]
    elif voice:
        items = [item for item in items if item["voice_status"] == voice]
    return {"items": deepcopy(items[offset:offset + limit]), "total": len(items)}


def shipment_detail(awb):
    detail = _details.get(awb)
    if detail is None:
        return None
    item = next(record for record in _records if record["awb"] == awb)
    result = {
        "shipment": {
            **item,
            "created_at": _time_ago(days=2),
            "updated_at": _time_ago(minutes=20),
        },
        "conversation": deepcopy(detail["conversation"]),
        "timeline": deepcopy(detail["conversation"]["timeline"]),
    }
    result["conversation"].pop("timeline", None)
    return result
