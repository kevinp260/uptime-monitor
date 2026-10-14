import socket
import ssl
from unittest.mock import patch

import httpx
from django.test import SimpleTestCase, override_settings

from monitoring.models import CheckResult
from monitoring.services.checker import check_http_monitor


class StubMonitor:
    url = "https://example.com/"
    timeout_seconds = 10
    expected_status_min = 200
    expected_status_max = 399
    follow_redirects = True


PUBLIC_DNS = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


class CheckerTests(SimpleTestCase):
    def check_with_handler(self, handler, monitor=None):
        client = httpx.Client(transport=httpx.MockTransport(handler))
        with patch("monitoring.services.checker.httpx.Client", return_value=client), patch(
            "monitoring.services.url_safety.socket.getaddrinfo", return_value=PUBLIC_DNS
        ):
            return check_http_monitor(monitor or StubMonitor())

    def test_success_records_status_final_url_and_latency(self):
        outcome = self.check_with_handler(lambda request: httpx.Response(204, request=request))
        self.assertTrue(outcome.success)
        self.assertEqual(outcome.status_code, 204)
        self.assertEqual(outcome.final_url, "https://example.com/")
        self.assertIsInstance(outcome.response_time_ms, int)

    def test_http_failure_statuses_are_normalized(self):
        for status in (404, 500, 502, 503, 504):
            with self.subTest(status=status):
                outcome = self.check_with_handler(lambda request, status=status: httpx.Response(status, request=request))
                self.assertFalse(outcome.success)
                self.assertEqual(outcome.error_type, CheckResult.ErrorType.HTTP_ERROR)
                self.assertEqual(outcome.status_code, status)
                self.assertIn(str(status), outcome.error_message)

    def test_redirects_are_followed_and_final_status_is_evaluated(self):
        requests = []

        def handler(request):
            requests.append(str(request.url))
            if request.url.path == "/":
                return httpx.Response(302, headers={"location": "/ready"}, request=request)
            return httpx.Response(200, request=request)

        outcome = self.check_with_handler(handler)
        self.assertTrue(outcome.success)
        self.assertEqual(outcome.final_url, "https://example.com/ready")
        self.assertEqual(len(requests), 2)

    def test_redirects_can_be_left_unfollowed(self):
        monitor = StubMonitor()
        monitor.follow_redirects = False
        outcome = self.check_with_handler(
            lambda request: httpx.Response(302, headers={"location": "/ready"}, request=request), monitor
        )
        self.assertTrue(outcome.success)
        self.assertEqual(outcome.status_code, 302)

    @override_settings(ALLOW_PRIVATE_TARGETS=False)
    def test_private_ip_target_is_blocked(self):
        monitor = StubMonitor()
        monitor.url = "http://127.0.0.1/admin"
        outcome = check_http_monitor(monitor)
        self.assertFalse(outcome.success)
        self.assertEqual(outcome.error_type, CheckResult.ErrorType.INVALID_URL)

    @override_settings(ALLOW_PRIVATE_TARGETS=False)
    def test_shared_address_space_is_blocked(self):
        # 100.64.0.0/10 is not "private" to Python's is_private, but holds carrier-grade
        # NAT, Tailscale addresses and metadata endpoints such as 100.100.100.200.
        for url in ("http://100.100.100.200/latest/meta-data/", "http://100.64.0.1/"):
            monitor = StubMonitor()
            monitor.url = url
            outcome = check_http_monitor(monitor)
            self.assertEqual(outcome.error_type, CheckResult.ErrorType.INVALID_URL, url)
        shared = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("100.101.102.103", 443))]
        with patch("monitoring.services.url_safety.socket.getaddrinfo", return_value=shared):
            outcome = check_http_monitor(StubMonitor())
        self.assertEqual(outcome.error_type, CheckResult.ErrorType.INVALID_URL)

    @override_settings(ALLOW_PRIVATE_TARGETS=False)
    def test_redirect_to_private_target_is_blocked_before_request(self):
        calls = []

        def handler(request):
            calls.append(str(request.url))
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest"}, request=request)

        outcome = self.check_with_handler(handler)
        self.assertFalse(outcome.success)
        self.assertEqual(outcome.error_type, CheckResult.ErrorType.INVALID_URL)
        self.assertEqual(len(calls), 1)

    def test_timeout_is_normalized(self):
        def handler(request):
            raise httpx.ReadTimeout("slow", request=request)

        outcome = self.check_with_handler(handler)
        self.assertEqual(outcome.error_type, CheckResult.ErrorType.TIMEOUT)
        self.assertNotIn("Traceback", outcome.error_message)

    def test_dns_failure_is_normalized(self):
        monitor = StubMonitor()
        with patch("monitoring.services.url_safety.socket.getaddrinfo", side_effect=socket.gaierror()):
            outcome = check_http_monitor(monitor)
        self.assertEqual(outcome.error_type, CheckResult.ErrorType.DNS_ERROR)

    def test_connection_refused_is_normalized(self):
        def handler(request):
            raise httpx.ConnectError("connection refused", request=request)

        outcome = self.check_with_handler(handler)
        self.assertEqual(outcome.error_type, CheckResult.ErrorType.CONNECTION_ERROR)

    def test_tls_failure_is_normalized(self):
        def handler(request):
            try:
                raise ssl.SSLError("certificate verify failed")
            except ssl.SSLError as exc:
                raise httpx.ConnectError("SSL failed", request=request) from exc

        outcome = self.check_with_handler(handler)
        self.assertEqual(outcome.error_type, CheckResult.ErrorType.TLS_ERROR)
