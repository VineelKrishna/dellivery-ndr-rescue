import hashlib
import json
import uuid
from http.client import HTTPException
import random
import re
import threading
import time
from collections import deque
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from app.incidents import merge_case, older_than

class TMSUnavailable(RuntimeError):
    pass


class TMSRequestError(RuntimeError):
    def __init__(self, code: str, message: str, ambiguous: bool = False, retry_after: float = 0.0):
        super().__init__(message)
        self.code = code
        self.ambiguous = ambiguous
        self.retry_after = max(0.0, retry_after)


class RateLimiter:
    def __init__(self, limit: int, interval: float = 60.0):
        self.limit = limit
        self.interval = interval
        self.calls = deque()
        self.lock = threading.Lock()

    def acquire(self):
        while True:
            with self.lock:
                now = time.monotonic()
                while self.calls and now - self.calls[0] >= self.interval:
                    self.calls.popleft()
                if len(self.calls) < self.limit:
                    self.calls.append(now)
                    return
                pause = max(0.01, self.interval - (now - self.calls[0]))
            time.sleep(pause)


_LIMITER_LOCK = threading.Lock()
_LIMITERS = {}


def _shared_limiter(base_url: str, limit: int, api_key: str):
    key = (base_url, limit, hashlib.sha256(api_key.encode()).digest())
    with _LIMITER_LOCK:
        if key not in _LIMITERS:
            _LIMITERS[key] = RateLimiter(limit)
        return _LIMITERS[key]


class TMSClient:
    """OpenAPI-aware TMS client. No undocumented route is sent by default."""

    ACTION_ENV = {
        "reschedule": "tms_reschedule_route",
        "address": "tms_address_route",
        "refusal": "tms_refusal_route",
        "prepaid": "tms_prepaid_route",
        "opt_out": "tms_opt_out_route",
    }
    ACTION_WORDS = {
        "shipment": ("shipment", "tracking", "awb"),
        "ndr": ("ndr", "failed delivery", "delivery exception"),
        "reschedule": ("reschedule", "re-attempt", "redelivery", "delivery slot", "schedule delivery"),
        "address": ("address", "delivery address", "pincode", "postal code"),
        "refusal": ("rto", "refusal", "refused", "return to origin"),
        "prepaid": ("prepaid", "payment method", "payment status", "cod conversion"),
        "opt_out": ("opt out", "unsubscribe", "stop messages"),
    }

    def __init__(self, settings, api_key: str = ""):
        self.settings = settings
        self.api_key = api_key or settings.tms_api_key
        self.limiter = _shared_limiter(settings.tms_base_url, min(30, settings.tms_rate_limit_per_minute), self.api_key)
        self._openapi = None
        self._openapi_lock = threading.Lock()
        self._operations = {}

    def _auth_headers(self):
        headers = {"Accept": "application/json", "User-Agent": "Dellivery-NDR-Rescue/1.0"}
        if self.api_key:
            value = (self.settings.tms_auth_scheme + " " + self.api_key).strip()
            headers[self.settings.tms_auth_header] = value
        return headers

    def _url(self, path, query=None):
        if re.match(r"^https?://", path):
            if not path.startswith(self.settings.tms_base_url + "/"):
                raise TMSUnavailable("Unexpected pagination host")
            base = path
        else:
            base = self.settings.tms_base_url + (path if path.startswith("/") else "/" + path)
        if query:
            joiner = "&" if "?" in base else "?"
            base += joiner + urlencode(query, doseq=True)
        return base

    def _request_once(self, method: str, path: str, query=None, body=None, idempotency_key: str = ""):
        if not self.api_key:
            raise TMSUnavailable("Set TMS_API_KEY before connecting to the sandbox")
        self.limiter.acquire()
        headers = self._auth_headers()
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        if idempotency_key and self.settings.tms_idempotency_confirmed and self.settings.tms_idempotency_header:
            headers[self.settings.tms_idempotency_header] = idempotency_key
        request = Request(self._url(path, query), data=data, method=method.upper(), headers=headers)
        try:
            with urlopen(request, timeout=self.settings.tms_timeout_seconds) as response:
                raw = response.read()
                if not raw:
                    return {}
                try:
                    return json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise TMSRequestError("malformed_response", "TMS returned a malformed JSON response", ambiguous=method.upper() != "GET") from exc
        except HTTPError as exc:
            if exc.code >= 500 and method.upper() != "GET":
                raise TMSRequestError("write_response_lost", "TMS write returned a server error; result may be unknown", ambiguous=True) from exc
            if exc.code == 429:
                try:
                    retry_after = float(exc.headers.get("Retry-After", "0"))
                except (TypeError, ValueError):
                    retry_after = 0.0
                raise TMSRequestError("rate_limited", "TMS rate limit response", retry_after=retry_after) from exc
            raise TMSRequestError("http_" + str(exc.code), "TMS rejected the request with HTTP " + str(exc.code), ambiguous=False) from exc
        except (TimeoutError, URLError, OSError, HTTPException) as exc:
            raise TMSRequestError("network_error", "TMS network request failed", ambiguous=method.upper() != "GET") from exc

    def _request(self, method, path, query=None, body=None, idempotency_key=""):
        attempts = 4 if method.upper() == "GET" else (3 if idempotency_key and self.settings.tms_idempotency_confirmed and self.settings.tms_idempotency_header else 1)
        ambiguous = False
        for index in range(attempts):
            try:
                return self._request_once(method, path, query, body, idempotency_key)
            except TMSRequestError as exc:
                ambiguous |= exc.ambiguous
                retryable = method.upper() == "GET" and (exc.code == "rate_limited" or exc.code.startswith("http_5") or exc.code == "network_error")
                retryable = retryable or (method.upper() != "GET" and attempts > 1 and (exc.ambiguous or exc.code == "rate_limited"))
                if not retryable or index + 1 >= attempts or exc.retry_after > 60:
                    exc.ambiguous = ambiguous
                    raise
                backoff = min(8.0, 0.35 * (2 ** index)) + random.uniform(0.0, 0.3)
                time.sleep(min(60.0, max(backoff, exc.retry_after)))
        raise TMSUnavailable("TMS request failed")

    def _load_openapi(self):
        if self._openapi is not None:
            return self._openapi
        with self._openapi_lock:
            if self._openapi is not None:
                return self._openapi
            candidates = list(dict.fromkeys([
                self.settings.tms_openapi_path,
                "/openapi.json",
                "/swagger.json",
                "/api/openapi.json",
                "/docs/openapi.json",
            ]))
            self._openapi = {}
            for path in candidates:
                try:
                    value = self._request("GET", path)
                    if isinstance(value, dict) and isinstance(value.get("paths"), dict):
                        self._openapi = value
                        break
                except TMSRequestError as exc:
                    if exc.code == "network_error" or exc.code == "rate_limited" or exc.code.startswith("http_5"):
                        break
                    continue
                except Exception:
                    continue
        return self._openapi

    def _specs(self):
        result = []
        spec = self._load_openapi()
        for path, methods in spec.get("paths", {}).items():
            if not isinstance(methods, dict):
                continue
            for method, operation in methods.items():
                if method.lower() not in {"get", "post", "put", "patch", "delete"} or not isinstance(operation, dict):
                    continue
                info = " ".join(str(operation.get(k, "")) for k in ("operationId", "summary", "description", "tags")).lower()
                info += " " + str(path).lower()
                result.append({"path": path, "method": method.upper(), "operation": operation, "info": info})
        return result

    def _configured_route(self, key):
        attr = "tms_shipment_route" if key == "shipment" else "tms_ndr_route" if key == "ndr" else self.ACTION_ENV.get(key)
        value = getattr(self.settings, attr, "") if attr else ""
        if value:
            if ":" in value:
                method, path = value.split(":", 1)
                return {"method": method.upper().strip(), "path": path.strip(), "operation": {}}
            return {"method": "GET" if key in {"shipment", "ndr"} else "POST", "path": value, "operation": {}}
        return None

    def _find_operation(self, key):
        configured = self._configured_route(key)
        if configured:
            return configured
        specs = self._specs()
        words = self.ACTION_WORDS[key]
        scored = []
        for item in specs:
            if key in {"shipment", "ndr"} and item["method"] != "GET":
                continue
            if key not in {"shipment", "ndr"} and item["method"] not in {"POST", "PUT", "PATCH"}:
                continue
            score = sum(4 if word in item["info"] else 0 for word in words)
            if key == "shipment" and re.search(r"\{(?:awb|tracking(?:_number)?|shipment_id)\}", item["path"], re.I):
                score += 9
            if key == "ndr" and "ndr" in item["info"]:
                score += 10
            if score:
                scored.append((score, item))
        if not scored:
            return None
        return max(scored, key=lambda pair: pair[0])[1]

    @staticmethod
    def _response_data(value):
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            if value.get("awb"):
                return value
            for key in ("data", "items", "results", "result", "shipment", "shipments", "ndr", "ndr_event", "events", "ndr_events", "records"):
                child = value.get(key)
                if isinstance(child, list):
                    return child
                if isinstance(child, dict):
                    nested = TMSClient._response_data(child)
                    return nested
        return value

    @staticmethod
    def _awb(shipment):
        if not isinstance(shipment, dict):
            return ""
        for key in ("awb", "tracking_number", "tracking_id", "shipment_id", "id"):
            if shipment.get(key) is not None:
                return str(shipment[key])
        return ""

    def _call_read_spec(self, spec, awb=""):
        path = spec["path"]
        operation = spec.get("operation", {})
        path_values = {"awb": awb, "tracking_number": awb, "tracking_id": awb, "shipment_id": awb, "id": awb}
        for param in re.findall(r"\{([^}]+)\}", path):
            if param not in path_values or not path_values[param]:
                raise TMSUnavailable("TMS read operation has an unsupported path parameter")
            path = path.replace("{" + param + "}", path_values[param])
        query = {}
        for param in operation.get("parameters", []):
            if not isinstance(param, dict) or param.get("in") != "query":
                continue
            name = param.get("name", "")
            if name.lower() in {"awb", "tracking_number", "tracking_id", "shipment_id"} and awb:
                query[name] = awb
        if not re.search(r"\{[^}]+\}", spec["path"]) and awb and not query and "shipment" in spec.get("info", ""):
            # Avoid inventing a query contract; callers should use a documented parameter or route override.
            raise TMSUnavailable("TMS shipment lookup has no documented AWB parameter")
        return self._request(spec["method"], path, query=query or None)

    def get_shipment(self, awb: str):
        spec = self._find_operation("shipment")
        if not spec:
            raise TMSUnavailable("No documented TMS shipment lookup was found; configure TMS_SHIPMENT_ROUTE")
        value = self._call_read_spec(spec, awb)
        data = self._response_data(value)
        if isinstance(data, list):
            match = next((item for item in data if self._awb(item).lower() == awb.lower()), None)
            if match is None:
                raise TMSUnavailable("Shipment AWB was not present in the TMS response")
            return match
        if isinstance(data, dict):
            for key in ("shipment", "record", "item"):
                child = data.get(key)
                if isinstance(child, dict) and any(name in child for name in ("awb", "tracking_number", "shipment_id", "ndr_reason", "reason")):
                    data = child
                    break
            if self._awb(data).lower() == awb.lower():
                return data
        raise TMSUnavailable("TMS returned an unsupported shipment response")

    def get_case(self, awb, *, open_only=False):
        shipment = self.get_shipment(awb)
        spec = self._find_operation("ndr")
        if not spec:
            raise TMSUnavailable("NDR feed unavailable")
        query = {"awb": awb, "status": "open"} if open_only else {"awb": awb}
        page = self._request("GET", spec["path"], query=query)
        rows = self._response_data(page)
        if isinstance(rows, dict):
            rows = [rows]
        matches = [r for r in rows if isinstance(r, dict) and self._awb(r) == awb] if isinstance(rows, list) else []
        if open_only and not matches:
            return None
        if not matches:
            rows = self._response_data(self._request("GET", spec["path"], query={"awb": awb, "status": "closed"}))
            matches = [r for r in rows if isinstance(r, dict) and self._awb(r) == awb] if isinstance(rows, list) else []
        if not matches:
            if shipment.get("opted_out"):
                return shipment
            raise TMSUnavailable("No matching NDR for this shipment")
        event = matches[0]
        for candidate in matches[1:]:
            if older_than(event, candidate):
                event = candidate
        return merge_case(event, shipment)

    def get_ndrs(self, status="open"):
        spec = self._find_operation("ndr")
        if not spec:
            raise TMSUnavailable("No documented TMS NDR listing was found; configure TMS_NDR_ROUTE")
        all_items, page = [], 1
        next_url = ""
        page_size = max(1, min(50, int(getattr(self.settings, "tms_ndr_page_size", 50))))
        visited = set()
        while len(visited) < 200:
            if (page, next_url) in visited:
                raise TMSUnavailable("Repeated NDR page")
            visited.add((page, next_url))
            if next_url:
                target = spec["path"] + next_url if next_url.startswith("?") else next_url
                value = self._request("GET", target)
            else:
                value = self._call_list_page(spec, page, status)
            data = self._response_data(value)
            if isinstance(data, dict):
                data = [data]
            if not isinstance(data, list):
                raise TMSUnavailable("TMS NDR response did not contain a list")
            all_items.extend(item for item in data if isinstance(item, dict))
            declared = self._has_next_page_marker(value)
            next_page = self._next_page(value)
            if declared:
                if not next_page:
                    break
                if isinstance(next_page, int):
                    page = next_page
                    next_url = ""
                else:
                    next_url = next_page
                    page += 1
            elif len(data) < page_size:
                break
            else:
                page += 1
        else:
            raise TMSUnavailable("NDR pagination exceeded page limit")
        return all_items

    def _call_list_page(self, spec, page, status):
        route = spec["path"]
        for name in re.findall(r"\{([^}]+)\}", route):
            return self._request(spec["method"], route.replace("{" + name + "}", str(page)))
        query = {}
        configured = self._configured_route("ndr") is not None
        if configured:
            query = {"status": status, "page": page,
                     "per_page": max(1, min(50, int(getattr(self.settings, "tms_ndr_page_size", 50))))}
        for param in spec.get("operation", {}).get("parameters", []):
            if param.get("in") != "query":
                continue
            name = str(param.get("name", "")).lower()
            if name in {"page", "page_number", "p"}:
                query[param["name"]] = page
            elif name in {"limit", "page_size", "per_page"}:
                query[param["name"]] = max(1, min(50, int(getattr(self.settings, "tms_ndr_page_size", 50))))
        if not query:
            # Standard pagination is used only for an operation explicitly documented as a collection.
            query = {"page": page, "limit": 50}
        return self._request(spec["method"], route, query=query)

    @staticmethod
    def _has_next_page_marker(value):
        if not isinstance(value, dict):
            return False
        for source in (value, value.get("meta", {}), value.get("pagination", {})):
            if isinstance(source, dict) and any(key in source for key in ("next_page", "next", "next_url", "next_page_url", "next_cursor", "next_page_token")):
                return True
        links = value.get("links")
        return isinstance(links, dict) and "next" in links

    @staticmethod
    def _next_page(value):
        if not isinstance(value, dict):
            return None
        links = value.get("links")
        if isinstance(links, dict) and links.get("next"):
            return str(links["next"])
        for source in (value, value.get("meta", {}), value.get("pagination", {})):
            if isinstance(source, dict):
                if "next_page" in source:
                    page = source.get("next_page")
                    if page in (None, "", False):
                        return None
                    if isinstance(page, int) or (isinstance(page, str) and page.isdigit()):
                        return int(page)
                    return str(page)
                for key in ("next", "next_url", "next_page_url"):
                    if source.get(key):
                        return str(source[key])
                token = source.get("next_cursor") or source.get("next_page_token")
                if token:
                    return "?cursor=" + str(token)
        return None

    def _schema_properties(self, operation):
        body = operation.get("requestBody", {})
        content = body.get("content", {}) if isinstance(body, dict) else {}
        schema = (content.get("application/json", {}) or {}).get("schema", {})
        ref = schema.get("$ref", "")
        if ref.startswith("#/components/schemas/"):
            spec = self._load_openapi()
            name = ref.rsplit("/", 1)[-1]
            schema = spec.get("components", {}).get("schemas", {}).get(name, {})
        return schema, schema.get("properties", {}), schema.get("required", [])

    @staticmethod
    def _payload_values(action, awb, details):
        values = {
            "awb": awb, "tracking_number": awb, "tracking_id": awb, "shipment_id": awb,
            "reason": details.get("reason") or action,
            "action": action, "operation": action,
        }
        aliases = {
            "reschedule": {
                "slot": details.get("new_slot"), "new_slot": details.get("new_slot"),
                "new_delivery_slot": details.get("new_slot"), "delivery_window": details.get("new_slot"),
                "requested_slot": details.get("new_slot"), "delivery_slot": details.get("new_slot"),
                "time_slot": details.get("delivery_time"), "preferred_time": details.get("delivery_time"),
                "requested_time": details.get("delivery_time"), "delivery_date": details.get("delivery_date"),
                "requested_date": details.get("delivery_date"), "requested_delivery_date": details.get("delivery_date"),
                "rescheduled_date": details.get("delivery_date"), "date": details.get("delivery_date"),
                "delivery_time": details.get("delivery_time"), "time": details.get("delivery_time"),
            },
            "address": {
                "address": details.get("address"), "new_address": details.get("address"),
                "customer_address": details.get("address"), "pincode": details.get("pincode"),
                "postal_code": details.get("pincode"), "zip_code": details.get("pincode"),
                "landmark": details.get("landmark"),
            },
            "refusal": {
                "confirmed": True, "rto": True, "rto_confirmed": True,
                "reason": details.get("reason") or "customer_refusal",
                "status": details.get("status") or "rto_confirmed",
            },
            "prepaid": {
                "payment_method": "prepaid", "payment_status": "prepaid", "is_prepaid": True,
                "prepaid": True, "status": "prepaid",
            },
        }
        values.update({k: v for k, v in aliases.get(action, {}).items() if v is not None})
        return values

    def _build_body(self, spec, action, awb, details):
        operation = spec.get("operation", {})
        schema, props, required = self._schema_properties(operation)
        if not props:
            if spec.get("operation"):
                raise TMSUnavailable("TMS write schema is unavailable; configure a documented route contract")
            if action == "reschedule":
                day = str(details.get("delivery_date") or "")
                slot = self._reattempt_slot(details)
                if not day or not slot:
                    raise TMSUnavailable("TMS re-attempt requires a valid date and one of morning, afternoon, or evening")
                return {"date": day, "slot": slot, "note": str(details.get("note") or details.get("new_slot") or "")}
            if action == "address":
                line1 = details.get("line1") or details.get("address") or ""
                required = {key: details.get(key) for key in ("landmark", "city", "pincode")}
                if not line1 or any(not value for value in required.values()):
                    raise TMSUnavailable("TMS address update requires line1, landmark, city, and pincode")
                return {"line1": line1, "landmark": required["landmark"], "city": required["city"], "pincode": required["pincode"]}
            if action == "prepaid":
                return {"mode": "prepaid"}
            if action == "refusal":
                return {"reason": str(details.get("reason") or "customer_refusal")}
            if action == "opt_out":
                return {}
            return {"awb": awb, **details}
        values = self._payload_values(action, awb, details)
        body = {}
        for key, property_schema in props.items():
            if key in values:
                body[key] = values[key]
            elif key.lower() in values:
                body[key] = values[key.lower()]
            elif isinstance(property_schema, dict) and property_schema.get("type") == "object":
                nested_props = property_schema.get("properties", {})
                nested = {name: values[name] for name in nested_props if name in values}
                missing_nested = [name for name in property_schema.get("required", []) if name not in nested]
                if missing_nested:
                    raise TMSUnavailable("TMS write requires fields that this agent cannot safely supply: " + ", ".join(missing_nested))
                if nested:
                    body[key] = nested
        missing = [name for name in required if name not in body and name not in re.findall(r"\{([^}]+)\}", spec["path"])]
        if missing:
            raise TMSUnavailable("TMS write requires fields that this agent cannot safely supply: " + ", ".join(missing))
        return body

    @staticmethod
    def _reattempt_slot(details):
        raw = str(details.get("delivery_time") or details.get("slot") or details.get("new_slot") or "").lower()
        if raw in {"morning", "afternoon", "evening"}:
            return raw
        if any(word in raw for word in ("morning", "subah", "सुबह", "காலை")):
            return "morning"
        if any(word in raw for word in ("afternoon", "noon", "dopahar", "दोपहर", "மதியம்")):
            return "afternoon"
        if any(word in raw for word in ("evening", "night", "shaam", "शाम", "மாலை", "இரவு")):
            return "evening"
        match = re.search(r"\b(\d{1,2})(?::\d{2})?\s*(am|pm)?\b", raw)
        if match:
            hour = int(match.group(1)) % 12 + (12 if match.group(2) == "pm" else 0)
            return "morning" if hour < 12 else "afternoon" if hour < 17 else "evening"
        return ""

    def write_action(self, action: str, awb: str, details: dict, idempotency_key: str):
        spec = self._find_operation(action)
        if not spec:
            raise TMSUnavailable("TMS does not document a " + action + " operation")
        path = spec["path"]
        for name in re.findall(r"\{([^}]+)\}", path):
            if name.lower() in {"awb", "tracking_number", "tracking_id", "shipment_id", "id"}:
                path = path.replace("{" + name + "}", awb)
            else:
                value = details.get(name)
                if value is None:
                    raise TMSUnavailable("TMS write route contains an unsupported path parameter")
                path = path.replace("{" + name + "}", str(value))
        body = self._build_body(spec, action, awb, details)
        result = self._request(spec["method"], path, body=body, idempotency_key=idempotency_key)
        if not isinstance(result, dict) or not result or (result.get("awb") and result["awb"] != awb):
            raise TMSRequestError("malformed_response", "Unconfirmed write", ambiguous=True)
        if result.get("error") or result.get("ok") is False or result.get("success") is False:
            raise TMSRequestError("rejected", "TMS rejected write")
        if not self.matches_outcome(result, action, details) and result not in ({"ok": True}, {"success": True}):
            raise TMSRequestError("unconfirmed", "Unexpected write state", ambiguous=True)
        return result

    def check_pincode(self, pincode: str):
        configured = getattr(self.settings, "tms_pincode_route", "") or "GET:/v1/pincodes/{pincode}"
        if ":" in configured:
            method, path = configured.split(":", 1)
        else:
            method, path = "GET", configured
        path = path.replace("{pincode}", str(pincode))
        value = self._request(method.strip().upper(), path.strip())
        if isinstance(value, dict):
            if str(value.get("pincode", pincode)) != pincode or value.get("valid") is False:
                return False
            for key in ("serviceable", "is_serviceable", "deliverable", "available"):
                if isinstance(value.get(key), bool):
                    return value[key]
            status = str(value.get("status") or value.get("serviceability") or "").strip().lower()
            if status in {"serviceable", "deliverable", "available", "active"}:
                return True
            if status in {"unserviceable", "not_serviceable", "undeliverable", "unavailable", "inactive"}:
                return False
        raise TMSUnavailable("TMS pincode response did not explicitly confirm serviceability")

    def create_sandbox_ndr(self, reason_code: str, language: str, customer_name: str = "Evaluation Customer"):
        route = getattr(self.settings, "tms_sandbox_ndr_route", "POST:/v1/sandbox/ndr")
        if ":" in route:
            method, path = route.split(":", 1)
        else:
            method, path = "POST", route
        return self._request(method.strip().upper(), path.strip(), body={
            "reason_code": reason_code, "language": language, "customer_name": customer_name,
        }, idempotency_key=str(uuid.uuid4()))

    def action_available(self, action: str):
        return self._find_operation(action) is not None

    @staticmethod
    def matches_outcome(shipment: dict, action: str, details: dict):
        if action == "reschedule":
            attempt = shipment.get("next_attempt") or {}
            return (isinstance(attempt, dict) and bool(details.get("delivery_date"))
                    and attempt.get("date") == details["delivery_date"]
                    and attempt.get("slot") == details.get("delivery_time") in {"morning", "afternoon", "evening"})
        if action == "address":
            address = shipment.get("address") or {}
            target = {"line1": details.get("line1") or details.get("address"),
                      **{k: details.get(k) for k in ("landmark", "city", "pincode")}}
            return isinstance(address, dict) and all(v and str(address.get(k, "")).casefold() == str(v).casefold()
                                                     for k, v in target.items())
        if action == "refusal":
            return str(shipment.get("status")).lower() in {"rto", "rto_confirmed", "rto_initiated", "return_to_origin"}
        if action == "prepaid":
            return str(shipment.get("payment_mode")).lower() in {"prepaid", "prepaid_pending"}
        if action == "opt_out":
            return shipment.get("opted_out") is True
        return False
