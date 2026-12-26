import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from app.tms import TMSClient, TMSRequestError, TMSUnavailable


def settings(**overrides):
    values = {
        "tms_base_url": "https://example.invalid",
        "tms_api_key": "",
        "tms_auth_header": "x-api-key",
        "tms_auth_scheme": "",
        "tms_idempotency_header": "",
        "tms_idempotency_confirmed": False,
        "tms_openapi_path": "/openapi.json",
        "tms_shipment_route": "",
        "tms_ndr_route": "GET:/v1/ndr",
        "tms_reschedule_route": "",
        "tms_address_route": "",
        "tms_refusal_route": "",
        "tms_prepaid_route": "",
        "tms_opt_out_route": "",
        "tms_pincode_route": "GET:/v1/pincodes/{pincode}",
        "tms_sandbox_ndr_route": "POST:/v1/sandbox/ndr",
        "tms_ndr_page_size": 50,
        "tms_rate_limit_per_minute": 30,
        "tms_timeout_seconds": 1,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class TMSClientTests(unittest.TestCase):
    def test_get_case_prefers_latest_attempt_over_stale_shipment_fields(self):
        client = TMSClient(settings())
        client.get_shipment = MagicMock(return_value={"awb": "A", "id": "shipment", "ndr_reason": "stale"})
        client._request = MagicMock(return_value={"data": [
            {"awb": "A", "attempt_no": "9", "id": "earlier"},
            {"awb": "A", "attempt_no": "10", "id": "latest", "reason_code": "ADDRESS_ISSUE"},
            {"awb": "A", "attempt_no": "8", "id": "oldest"},
        ]})
        current = client.get_case("A")
        self.assertEqual("latest", current["id"])
        self.assertEqual("ADDRESS_ISSUE", current["ndr_reason"])

    def test_pagination_reads_multiple_pages(self):
        client = TMSClient(settings())
        calls = []

        def request(method, path, query=None, body=None, idempotency_key=""):
            calls.append(query)
            if query["page"] == 1:
                return {"data": [{"awb": str(i)} for i in range(100)]}
            return {"data": [{"awb": "100"}, {"awb": "101"}]}

        client._request = request
        result = client.get_ndrs()
        self.assertEqual(102, len(result))
        self.assertEqual(2, len(calls))

    def test_retry_after_and_lost_write_preserve_key(self):
        client = TMSClient(settings(tms_idempotency_confirmed=True, tms_idempotency_header="Idempotency-Key"), "test")
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"ok":true}'
        throttled = HTTPError("https://example.invalid", 429, "wait", {"Retry-After": "4"}, None)
        with patch("app.tms.urlopen", side_effect=[TimeoutError(), throttled, response]) as send, \
                patch("app.tms.time.sleep") as sleep:
            reply = client._request("POST", "/write", body={"slot": "morning"}, idempotency_key="operation-1")
        self.assertTrue(reply["ok"])
        self.assertEqual(4, sleep.call_args.args[0])
        requests = [call.args[0] for call in send.call_args_list]
        self.assertEqual(["operation-1"] * 3, [req.get_header("Idempotency-key") for req in requests])
        self.assertEqual(1, len({req.data for req in requests}))

    def test_reconciliation_requires_current_slot_and_date(self):
        target = {"delivery_date": "2026-12-23", "delivery_time": "evening"}
        attempted = {"date": "2026-12-23", "slot": "evening"}
        shipment = {"timeline": [attempted], "next_attempt": {**attempted, "slot": "morning"}}
        self.assertFalse(TMSClient.matches_outcome(shipment, "reschedule", target))
        shipment["next_attempt"] = attempted
        self.assertTrue(TMSClient.matches_outcome(shipment, "reschedule", target))

    def test_distinct_tenants_have_separate_rate_limits(self):
        self.assertIsNot(TMSClient(settings(), "first").limiter, TMSClient(settings(), "second").limiter)

    def test_unknown_write_route_fails_closed(self):
        client = TMSClient(settings(tms_reschedule_route=""))
        client._openapi = {"paths": {}}
        with self.assertRaises(TMSUnavailable):
            client.write_action("reschedule", "A-1", {"new_slot": "tomorrow evening"}, "key")

    def test_configured_routes_use_exact_sandbox_payloads(self):
        config = settings(
            tms_reschedule_route="POST:/v1/shipments/{awb}/reattempt",
            tms_address_route="POST:/v1/shipments/{awb}/address",
            tms_refusal_route="POST:/v1/shipments/{awb}/rto",
            tms_prepaid_route="POST:/v1/shipments/{awb}/payment-mode",
            tms_opt_out_route="POST:/v1/shipments/{awb}/opt-out",
        )
        client = TMSClient(config)
        captured = []
        client._request = lambda method, path, query=None, body=None, idempotency_key="": captured.append((method, path, body, idempotency_key)) or {"ok": True}
        client.write_action("reschedule", "A-1", {
            "new_slot": "tomorrow evening", "delivery_date": "2026-12-23", "delivery_time": "evening",
        }, "key-reschedule")
        client.write_action("address", "A-2", {
            "address": "10 MG Road", "landmark": "Metro", "city": "Bengaluru", "pincode": "560001",
        }, "key-address")
        client.write_action("refusal", "A-3", {"reason": "customer_refusal"}, "key-rto")
        client.write_action("prepaid", "A-4", {"payment_method": "prepaid"}, "key-prepaid")
        client.write_action("opt_out", "A-5", {}, "key-optout")
        self.assertEqual(("POST", "/v1/shipments/A-1/reattempt", {
            "date": "2026-12-23", "slot": "evening", "note": "tomorrow evening",
        }, "key-reschedule"), captured[0])
        self.assertEqual(("POST", "/v1/shipments/A-2/address", {
            "line1": "10 MG Road", "landmark": "Metro", "city": "Bengaluru", "pincode": "560001",
        }, "key-address"), captured[1])
        self.assertEqual(("POST", "/v1/shipments/A-3/rto", {"reason": "customer_refusal"}, "key-rto"), captured[2])
        self.assertEqual(("POST", "/v1/shipments/A-4/payment-mode", {"mode": "prepaid"}, "key-prepaid"), captured[3])
        self.assertEqual(("POST", "/v1/shipments/A-5/opt-out", {}, "key-optout"), captured[4])

    def test_documented_ndr_next_page_and_null_terminal_marker(self):
        client = TMSClient(settings())
        calls = []

        def request(method, path, query=None, body=None, idempotency_key=""):
            calls.append((path, query))
            if query["page"] == 1:
                return {"ndr_events": [{"awb": str(i)} for i in range(50)], "next_page": 2}
            return {"ndr_events": [{"awb": "last"}], "next_page": None}

        client._request = request
        items = client.get_ndrs()
        self.assertEqual(51, len(items))
        self.assertEqual([1, 2], [query["page"] for _path, query in calls])
        self.assertEqual("open", calls[0][1]["status"])
        self.assertEqual(50, calls[0][1]["per_page"])

    def test_pincode_serviceability_requires_explicit_boolean(self):
        client = TMSClient(settings())
        client._request = lambda *args, **kwargs: {"serviceable": False}
        self.assertFalse(client.check_pincode("560001"))
        client._request = lambda *args, **kwargs: {"pincode": "560001"}
        with self.assertRaises(TMSUnavailable):
            client.check_pincode("560001")

    def test_documented_reschedule_schema_receives_normalized_fields(self):
        client = TMSClient(settings())
        client._openapi = {
            "paths": {
                "/v1/shipments/{awb}/reschedule": {
                    "post": {
                        "summary": "Reschedule delivery for shipment",
                        "parameters": [],
                        "requestBody": {"content": {"application/json": {"schema": {
                            "type": "object",
                            "properties": {"delivery_date": {"type": "string"},
                                           "delivery_time": {"type": "string"}},
                            "required": ["delivery_date", "delivery_time"],
                        }}}},
                    }
                }
            }
        }
        captured = {}
        client._request = lambda method, path, query=None, body=None, idempotency_key="": captured.update({
            "method": method, "path": path, "body": body,
        }) or {"success": True}
        client.write_action("reschedule", "A-11", {
            "new_slot": "tomorrow evening", "delivery_date": "2026-12-22", "delivery_time": "evening",
        }, "stable-key")
        self.assertEqual("/v1/shipments/A-11/reschedule", captured["path"])
        self.assertEqual({"delivery_date": "2026-12-22", "delivery_time": "evening"}, captured["body"])

    def test_ambiguous_write_is_not_retried_without_documented_idempotency(self):
        client = TMSClient(settings())
        attempts = []

        def request_once(method, path, query=None, body=None, idempotency_key=""):
            attempts.append(method)
            raise TMSRequestError("write_response_lost", "unknown", ambiguous=True)

        client._request_once = request_once
        with self.assertRaises(TMSRequestError):
            client._request("POST", "/documented/write", body={"awb": "A-1"})
        self.assertEqual(["POST"], attempts)

    def test_clients_share_the_tms_rate_limiter(self):
        config = settings()
        first = TMSClient(config)
        second = TMSClient(config)
        self.assertIs(first.limiter, second.limiter)

    def test_safe_read_retries_transient_server_failure(self):
        client = TMSClient(settings())
        calls = []

        def request_once(method, path, query=None, body=None, idempotency_key=""):
            calls.append(method)
            if len(calls) == 1:
                raise TMSRequestError("http_500", "server error")
            return {"ok": True}

        client._request_once = request_once
        self.assertEqual({"ok": True}, client._request("GET", "/read"))
        self.assertEqual(["GET", "GET"], calls)


if __name__ == "__main__":
    unittest.main()
