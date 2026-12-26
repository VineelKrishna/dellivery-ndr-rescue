"""NDR identity is independent of the shipment tracking number."""
import hashlib
from datetime import datetime, timezone


def attempt_number(event):
    try:
        return int(event.get("attempt_no") or event.get("attempt_number") or 0)
    except (TypeError, ValueError):
        return 0


def attempted_at(event):
    try:
        dt = datetime.fromisoformat(str(event["attempted_at"]).replace("Z", "+00:00"))
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    except (KeyError, ValueError, OverflowError):
        return None


def merge_case(event, shipment):
    """Keep shipment attributes but take attempt identity and reason from the NDR."""
    case = {**event, **shipment}
    for field in ("ndr_event_id", "ndr_id", "event_id", "id", "attempt_no", "attempt_number", "attempted_at"):
        case.pop(field, None)
        if event.get(field) is not None:
            case[field] = event[field]
    for field in ("reason_code", "courier_remark", "preferred_language"):
        if event.get(field):
            case[field] = event[field]
    reason = event.get("reason_code") or event.get("ndr_reason") or event.get("failure_reason") or event.get("reason")
    if reason:
        case["ndr_reason"] = reason
    if event.get("opted_out"):
        case["opted_out"] = True
    return case


def attempt_identity(event):
    for key in ("ndr_event_id", "ndr_id", "event_id", "id"):
        if event.get(key) is not None and str(event[key]).strip():
            return str(event[key]).strip()
    if attempt_number(event):
        return "attempt:" + str(attempt_number(event))
    if attempted_at(event):
        return "time:" + attempted_at(event).isoformat()
    return None


def incident_id(event):
    identity = attempt_identity(event)
    if identity:
        return identity
    # Retain the original fallback for feeds without any attempt information.
    reason = event.get("ndr_reason") or event.get("reason_code") or event.get("reason") or "unknown"
    return hashlib.sha256((event["awb"] + ":" + str(reason)).encode()).hexdigest()[:24]


def older_than(candidate, current):
    left, right = attempt_number(candidate), attempt_number(current)
    if left and right and left != right:
        return left < right
    a, b = attempted_at(candidate), attempted_at(current)
    return bool(a and b and a < b)
