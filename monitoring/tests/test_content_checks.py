import gzip
import json
import socket
import uuid
from pathlib import Path
from unittest.mock import patch

import httpx
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from monitoring.models import CheckResult, Incident, Monitor, NotificationEvent
from monitoring.services.checker import check_http_monitor
from monitoring.services.content_checks import (
    JS_SHELL_HINT,
    evaluate_content,
    json_lookup,
    json_value_matches,
    looks_like_js_app,
    parse_json_path,
)
from monitoring.services.state_machine import record_check_outcome
from monitoring.tasks import send_notification_event
from monitoring.tests.factories import create_monitor, force_otp_login


# Shared with agent/internal/content/content_test.go so both checkers agree.
JS_APP_PAGES = json.loads((Path(settings.BASE_DIR) / "agent" / "testdata" / "pages" / "js_app.json").read_text())["pages"]

PUBLIC_DNS = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


class Stub:
    url = "https://example.com/"
    timeout_seconds = 10
    expected_status_min = 200
    expected_status_max = 399
    follow_redirects = True

    def __init__(self, **checks):
        self.keyword_present = checks.get("keyword_present", "")
        self.keyword_absent = checks.get("keyword_absent", "")
        self.json_path = checks.get("json_path", "")
        self.json_expected = checks.get("json_expected", "")


def evaluate(body, *, truncated=False, max_bytes=131072, **checks):
    if isinstance(body, (dict, list)):
        body = json.dumps(body)
    return evaluate_content(Stub(**checks), body.encode(), truncated=truncated, max_bytes=max_bytes)


class PathAndValueTests(SimpleTestCase):
    def test_parse_paths(self):
        self.assertEqual(parse_json_path("checks.database"), ["checks", "database"])
        self.assertEqual(parse_json_path("$.items.0.state"), ["items", "0", "state"])
        for bad in ("", "a..b", "has space", ".lead"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_json_path(bad)

    def test_lookup_handles_lists_and_missing(self):
        data = {"items": [{"state": "ok"}, {"state": "down"}], "n": 0}
        self.assertEqual(json_lookup(data, ["items", "1", "state"]), (True, "down"))
        self.assertEqual(json_lookup(data, ["items", "-1", "state"]), (True, "down"))
        self.assertEqual(json_lookup(data, ["items", "5"]), (False, None))
        self.assertEqual(json_lookup(data, ["n", "x"]), (False, None))
        self.assertEqual(json_lookup(data, ["n"]), (True, 0))

    def test_value_comparison(self):
        self.assertTrue(json_value_matches("ok", "ok"))
        self.assertFalse(json_value_matches("OK", "ok"))  # strings are exact
        self.assertTrue(json_value_matches(True, "True"))
        self.assertTrue(json_value_matches(None, "null"))
        self.assertTrue(json_value_matches(1, "1.0"))
        self.assertFalse(json_value_matches(1, "one"))
        self.assertTrue(json_value_matches([], "[]"))
        self.assertTrue(json_value_matches({"a": 1}, '{"a": 1}'))


class EvaluateContentTests(SimpleTestCase):
    def test_keyword_present_is_case_insensitive(self):
        self.assertTrue(evaluate("<h1>Welcome — SIGN IN</h1>", keyword_present="Sign in").ok)
        result = evaluate("<h1>Something went wrong</h1>", keyword_present="Sign in")
        self.assertFalse(result.ok)
        self.assertEqual(result.message, 'Expected text "Sign in" not found')

    def test_missing_keyword_in_truncated_page_says_so(self):
        result = evaluate("x" * 100, truncated=True, max_bytes=2048, keyword_present="footer")
        self.assertIn("not found in the first 2 KB", result.message)

    def test_javascript_app_pages_are_recognised(self):
        for page in JS_APP_PAGES:
            with self.subTest(page["name"]):
                self.assertEqual(looks_like_js_app(page["html"]), page["js_app"])

    def test_missing_keyword_on_javascript_app_explains_why(self):
        shell = next(page["html"] for page in JS_APP_PAGES if page["name"] == "vite react shell")
        result = evaluate(shell, keyword_present="Sign in")
        self.assertFalse(result.ok)
        self.assertEqual(result.message, f'Expected text "Sign in" not found. {JS_SHELL_HINT}')
        # Text that is in the page source still matches.
        self.assertTrue(evaluate(shell, keyword_present="Expenshare").ok)

    def test_missing_keyword_on_server_rendered_page_has_no_hint(self):
        for page in JS_APP_PAGES:
            if not page["js_app"]:
                with self.subTest(page["name"]):
                    result = evaluate(page["html"], keyword_present="text that is nowhere")
                    self.assertEqual(result.message, 'Expected text "text that is nowhere" not found')

    def test_truncated_page_gets_no_javascript_hint(self):
        result = evaluate('<div id="root"></div><script src="/a.js"></script>', truncated=True, max_bytes=2048, keyword_present="x")
        self.assertEqual(result.message, 'Expected text "x" not found in the first 2 KB')

    def test_keyword_absent(self):
        self.assertTrue(evaluate("All good", keyword_absent="maintenance").ok)
        result = evaluate("Down for Maintenance", keyword_absent="maintenance")
        self.assertEqual(result.message, 'Unwanted text "maintenance" found')

    def test_json_field_must_equal_expected(self):
        body = {"status": "degraded", "checks": {"database": "error", "redis": "ok"}}
        self.assertTrue(evaluate(body, json_path="checks.redis", json_expected="ok").ok)
        result = evaluate(body, json_path="checks.database", json_expected="ok")
        self.assertEqual(result.message, 'JSON field checks.database is "error", expected "ok"')

    def test_json_field_without_expected_must_exist_and_not_be_null(self):
        self.assertTrue(evaluate({"version": "1.2"}, json_path="version").ok)
        self.assertTrue(evaluate({"healthy": False}, json_path="healthy").ok)  # exists; compare with expected for truth
        self.assertEqual(evaluate({}, json_path="version").message, "JSON field version is missing")
        self.assertEqual(evaluate({"version": None}, json_path="version").message, "JSON field version is null")

    def test_json_non_string_values_are_shown_compactly(self):
        result = evaluate({"ok": False}, json_path="ok", json_expected="true")
        self.assertEqual(result.message, 'JSON field ok is false, expected "true"')
        long_value = {"detail": "x" * 500}
        message = evaluate(long_value, json_path="detail", json_expected="y").message
        self.assertLess(len(message), 140)

    def test_invalid_or_truncated_json(self):
        self.assertEqual(evaluate("<html>", json_path="status").message, "Response is not valid JSON")
        self.assertEqual(
            evaluate('{"status": "ok"', truncated=True, max_bytes=1024, json_path="status").message,
            "JSON response is larger than 1 KB",
        )

    def test_checks_run_in_order_and_all_must_pass(self):
        body = '{"status": "ok", "note": "maintenance window"}'
        result = evaluate(body, keyword_present="status", keyword_absent="maintenance", json_path="status", json_expected="ok")
        self.assertEqual(result.message, 'Unwanted text "maintenance" found')

    def test_unknown_charset_falls_back_to_utf8(self):
        result = evaluate_content(Stub(keyword_present="héllo"), "héllo".encode(), truncated=False, max_bytes=1024, encoding="x-made-up")
        self.assertTrue(result.ok)


@override_settings(CONTENT_CHECK_MAX_BYTES=4096)
class CheckerContentTests(SimpleTestCase):
    def run_check(self, handler, **checks):
        client = httpx.Client(transport=httpx.MockTransport(handler))
        with patch("monitoring.services.checker.httpx.Client", return_value=client), patch(
            "monitoring.services.url_safety.socket.getaddrinfo", return_value=PUBLIC_DNS
        ):
            return check_http_monitor(Stub(**checks))

    def test_200_error_page_fails_with_content_error(self):
        outcome = self.run_check(
            lambda request: httpx.Response(200, text="<h1>Internal error</h1>", request=request),
            keyword_present="Expenshare",
        )
        self.assertFalse(outcome.success)
        self.assertEqual(outcome.status_code, 200)
        self.assertEqual(outcome.error_type, CheckResult.ErrorType.CONTENT_ERROR)
        self.assertEqual(outcome.error_message, 'Expected text "Expenshare" not found')
        self.assertIsInstance(outcome.response_time_ms, int)

    def test_healthy_json_endpoint_passes(self):
        outcome = self.run_check(
            lambda request: httpx.Response(200, json={"status": "ok", "checks": {"database": "ok"}}, request=request),
            json_path="checks.database",
            json_expected="ok",
        )
        self.assertTrue(outcome.success)
        self.assertEqual(outcome.error_type, "")

    def test_body_is_capped(self):
        page = "a" * 10000 + "needle"
        outcome = self.run_check(lambda request: httpx.Response(200, text=page, request=request), keyword_present="needle")
        self.assertFalse(outcome.success)
        self.assertIn("not found in the first 4 KB", outcome.error_message)

    def test_compressed_bodies_are_decoded(self):
        def handler(request):
            return httpx.Response(
                200, content=gzip.compress(b"<p>Sign in</p>"), headers={"content-encoding": "gzip"}, request=request
            )

        self.assertTrue(self.run_check(handler, keyword_present="sign in").success)

    def test_content_is_checked_on_the_final_redirect_target(self):
        def handler(request):
            if request.url.path == "/":
                return httpx.Response(302, headers={"location": "/login"}, text="Sign in elsewhere", request=request)
            return httpx.Response(200, text="Maintenance in progress", request=request)

        outcome = self.run_check(handler, keyword_absent="maintenance")
        self.assertFalse(outcome.success)
        self.assertEqual(outcome.final_url, "https://example.com/login")

    def test_http_errors_win_over_content_checks(self):
        outcome = self.run_check(
            lambda request: httpx.Response(503, text="Sign in", request=request), keyword_present="Sign in"
        )
        self.assertEqual(outcome.error_type, CheckResult.ErrorType.HTTP_ERROR)

    def test_body_is_not_read_without_content_checks(self):
        class Exploding(httpx.SyncByteStream):
            def __iter__(self):
                raise AssertionError("body should not be read")

        outcome = self.run_check(lambda request: httpx.Response(200, stream=Exploding(), request=request))
        self.assertTrue(outcome.success)


@override_settings(
    EMAIL_ENABLED=True,
    ALERT_EMAIL_TO=["owner@example.com"],
    DEFAULT_FROM_EMAIL="monitor@example.com",
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    WEB_PUSH_ENABLED=False,
)
class ContentOutageTests(TestCase):
    def test_content_failures_follow_the_normal_outage_flow(self):
        monitor = create_monitor(current_state="UP", keyword_present="Sign in", failure_threshold=2)
        from monitoring.services.checker import CheckOutcome

        failed = CheckOutcome(False, 200, 90, CheckResult.ErrorType.CONTENT_ERROR, 'Expected text "Sign in" not found')
        record_check_outcome(monitor.pk, uuid.uuid4(), failed)
        self.assertFalse(Incident.objects.exists())
        record_check_outcome(monitor.pk, uuid.uuid4(), failed)
        incident = Incident.objects.get()
        self.assertEqual(incident.initial_error_type, "CONTENT_ERROR")
        send_notification_event.run(NotificationEvent.objects.get().pk)
        self.assertEqual(mail.outbox[0].subject, "[DOWN] Example — content check failed")
        self.assertIn('Error: Expected text "Sign in" not found', mail.outbox[0].body)


class ContentFormTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("owner", password="test-password")
        force_otp_login(self.client, self.user)
        self.monitor = create_monitor()

    def post(self, **extra):
        data = {
            "name": "Example",
            "url": "https://example.com/healthz",
            "enabled": "on",
            "interval_seconds": 300,
            "timeout_seconds": 10,
            "failure_threshold": 2,
            "recovery_threshold": 1,
            "expected_status_min": 200,
            "expected_status_max": 399,
            "follow_redirects": "on",
            "slow_alerts_enabled": "on",
        }
        data.update(extra)
        return self.client.post(reverse("monitoring:monitor_edit", args=[self.monitor.pk]), data)

    def test_saves_trimmed_content_checks_and_shows_them(self):
        response = self.post(keyword_present="  Sign in ", json_path="checks.database", json_expected=" ok ")
        self.assertEqual(response.status_code, 302)
        self.monitor.refresh_from_db()
        self.assertEqual(
            (self.monitor.keyword_present, self.monitor.json_path, self.monitor.json_expected),
            ("Sign in", "checks.database", "ok"),
        )
        detail = self.client.get(reverse("monitoring:monitor_detail", args=[self.monitor.pk]))
        self.assertContains(detail, "Page must contain")
        self.assertContains(detail, "<code>checks.database</code>", html=True)

    def test_rejects_bad_path_and_expected_without_path(self):
        response = self.post(json_path="checks..db")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Use dot-separated field names")
        response = self.post(json_expected="ok")
        self.assertContains(response, "Enter the JSON field to compare")
        self.monitor.refresh_from_db()
        self.assertEqual(self.monitor.json_path, "")

    def test_form_explains_the_feature(self):
        response = self.client.get(reverse("monitoring:monitor_edit", args=[self.monitor.pk]))
        self.assertContains(response, "Content checks")
        self.assertContains(response, "only its first 128 KB is searched")
        self.assertFalse(Monitor.objects.get(pk=self.monitor.pk).has_content_checks)


class Streamed(httpx.SyncByteStream):
    """A response body delivered in chunks, like a real network response."""

    def __init__(self, body, chunk=8192):
        self.body, self.chunk = body, chunk

    def __iter__(self):
        for start in range(0, len(self.body), self.chunk):
            yield self.body[start : start + self.chunk]


@override_settings(CONTENT_CHECK_MAX_BYTES=4096, ALLOW_PRIVATE_TARGETS=True)
class BodyReadingSafetyTests(SimpleTestCase):
    """Regression tests from code review: body reading must stay bounded in time and memory."""

    def run_check(self, handler, **checks):
        client = httpx.Client(transport=httpx.MockTransport(handler))
        with patch("monitoring.services.checker.httpx.Client", return_value=client), patch(
            "monitoring.services.url_safety.socket.getaddrinfo", return_value=PUBLIC_DNS
        ):
            return check_http_monitor(Stub(**checks))

    def test_compressed_body_cannot_exhaust_memory(self):
        import tracemalloc

        bomb = gzip.compress(b"\0" * (64 * 1024 * 1024), compresslevel=9)  # ~65 KB -> 64 MB
        tracemalloc.start()
        outcome = self.run_check(
            lambda request: httpx.Response(200, stream=Streamed(bomb), headers={"content-encoding": "gzip"}, request=request),
            keyword_present="needle",
        )
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        self.assertEqual(outcome.error_message, 'Expected text "needle" not found in the first 4 KB')
        self.assertLess(peak, 8 * 1024 * 1024, f"peak memory {peak / 1e6:.1f} MB")

    def test_deflate_with_and_without_zlib_header(self):
        import zlib

        raw = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        raw_body = raw.compress(b"<p>Sign in</p>") + raw.flush()
        for body in (zlib.compress(b"<p>Sign in</p>"), raw_body):
            outcome = self.run_check(
                lambda request, body=body: httpx.Response(
                    200, stream=Streamed(body, chunk=5), headers={"content-encoding": "deflate"}, request=request
                ),
                keyword_present="sign in",
            )
            self.assertTrue(outcome.success, outcome)

    def test_unsupported_encoding_is_reported(self):
        outcome = self.run_check(
            lambda request: httpx.Response(200, stream=Streamed(b"x"), headers={"content-encoding": "br"}, request=request),
            keyword_present="x",
        )
        self.assertEqual(outcome.error_message, "Response uses an unsupported Content-Encoding (br)")

    def test_only_gzip_and_deflate_are_requested(self):
        seen = {}

        def handler(request):
            seen["accept"] = request.headers.get("accept-encoding")
            return httpx.Response(200, text="ok", request=request)

        self.run_check(handler, keyword_present="ok")
        self.assertEqual(seen["accept"], "gzip, deflate")


class DeadlineTests(SimpleTestCase):
    """A real local server that drip-feeds its body must not hold a check past its timeout."""

    def test_drip_fed_body_times_out(self):
        import threading
        import time
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class Drip(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    for _ in range(50):  # one byte every 0.2 s for 10 s
                        self.wfile.write(b"1\r\nx\r\n")
                        self.wfile.flush()
                        time.sleep(0.2)
                    self.wfile.write(b"0\r\n\r\n")
                except OSError:
                    pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Drip)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        monitor = Stub(keyword_present="never-there")
        monitor.url = f"http://127.0.0.1:{server.server_address[1]}/"
        monitor.timeout_seconds = 1
        with override_settings(ALLOW_PRIVATE_TARGETS=True):
            started = time.monotonic()
            outcome = check_http_monitor(monitor)
        self.assertEqual((outcome.error_type, outcome.error_message), ("TIMEOUT", "Request exceeded 1 seconds"))
        self.assertLess(time.monotonic() - started, 2.5)
