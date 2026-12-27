import io
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from scripts.check_release import request


class ReleaseCheckTests(unittest.TestCase):
    url = "https://example.invalid/api/eval/conversations/private-id/messages"

    def setUp(self):
        opener = patch("scripts.check_release.build_opener")
        self.open = opener.start().return_value.open
        self.addCleanup(opener.stop)

    def test_unexpected_http_error_names_inferred_method_and_status(self):
        for method, body in (("GET", None), ("POST", {"tms_api_key": "private-key"})):
            with self.subTest(method=method):
                self.open.side_effect = HTTPError(self.url, 503, "private-error", {}, io.BytesIO(b"private-body"))
                with self.assertRaises(SystemExit) as caught:
                    request(self.url, body, token="private-token")
                self.assertEqual(f"{method} failed with HTTP 503, expected 200", str(caught.exception))

    def test_expected_http_error_still_returns_the_json(self):
        self.open.side_effect = HTTPError(self.url, 401, "Unauthorized", {}, io.BytesIO(b'{"error":"denied"}'))
        self.assertEqual({"error": "denied"}, request(self.url, expected=401))

    def test_transport_errors_do_not_expose_request_details(self):
        for error in (URLError("private-url"), TimeoutError("private-url")):
            with self.subTest(error=type(error).__name__):
                self.open.side_effect = error
                with self.assertRaises(SystemExit) as caught:
                    request(self.url, {})
                self.assertEqual(f"POST request failed ({type(error).__name__})", str(caught.exception))

    def test_html_wakeup_page_and_non_object_json_report_clear_failures(self):
        response = self.open.return_value
        response.status = 200
        for data, message in ((b"<html>Loading</html>", "invalid JSON"), (b"[]", "expected a JSON object")):
            with self.subTest(data=data):
                response.read.return_value = data
                with self.assertRaisesRegex(SystemExit, "GET returned HTTP 200.*" + message):
                    request(self.url)
