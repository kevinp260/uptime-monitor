import socket
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import httpx
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from monitoring.models import CheckResult, Incident, Monitor, MonitorWarning
from monitoring.services import charts, stats
from monitoring.services.checker import check_http_monitor
from monitoring.tests.factories import create_monitor, force_otp_login


def svg_ok(markup):
    root = ET.fromstring(str(markup))
    assert root.tag.endswith("svg"), root.tag
    return root


class PercentileAndLevelTests(SimpleTestCase):
    def test_percentile_interpolates(self):
        values = [100, 200, 300, 400]
        self.assertEqual(stats.percentile(values, 50), 250)
        self.assertEqual(stats.percentile(values, 0), 100)
        self.assertEqual(stats.percentile(values, 100), 400)
        self.assertIsNone(stats.percentile([], 50))

    def test_strip_levels_separate_failed_checks_from_outages(self):
        self.assertEqual(stats.strip_level(0, 0), "none")
        self.assertEqual(stats.strip_level(12, 12), "ok")
        self.assertEqual(stats.strip_level(11, 12), "degraded")
        self.assertEqual(stats.strip_level(12, 12, outage=True), "bad")
        self.assertEqual(stats.strip_level(0, 0, outage=True), "bad")

    @override_settings(SLOW_RESPONSE_FACTOR=3, SLOW_RESPONSE_MIN_MS=500)
    def test_automatic_threshold(self):
        self.assertIsNone(stats.automatic_slow_threshold(None, None))
        self.assertEqual(stats.automatic_slow_threshold(100, 150), 500)  # floor
        self.assertEqual(stats.automatic_slow_threshold(400, 600), 1200)  # 3 x median
        self.assertEqual(stats.automatic_slow_threshold(400, 1500), 1500)  # usual p95 is already slow

    @override_settings(SLOW_RESPONSE_FACTOR=3, SLOW_RESPONSE_MIN_MS=500)
    def test_gauge_zones_and_failed_state(self):
        monitor = Monitor(latency_baseline_ms=200, latency_baseline_p95_ms=350, last_response_time_ms=420)
        scale = stats.gauge_scale(monitor)
        self.assertEqual((scale.normal_max, scale.slow_at), (350, 600))
        self.assertEqual(scale.zone, "degraded")
        self.assertGreaterEqual(scale.scale_max, 900)

        monitor.last_checked_at = timezone.now()
        monitor.last_error = "HTTP 502 Bad Gateway"
        failed = stats.gauge_scale(monitor)
        self.assertEqual(failed.zone, "failed")
        self.assertIsNone(failed.value_ms)


class AggregationTests(TestCase):
    def setUp(self):
        self.monitor = create_monitor(current_state="UP")
        self.now = timezone.now().replace(minute=40, second=0, microsecond=0)

    def add(self, minutes_ago, success=True, ms=100):
        CheckResult.objects.create(
            monitor=self.monitor,
            checked_at=self.now - timedelta(minutes=minutes_ago),
            success=success,
            status_code=200 if success else 502,
            response_time_ms=ms,
        )

    def test_hourly_buckets_and_outage_flag(self):
        self.add(5, ms=100)
        self.add(10, ms=300)
        self.add(65, success=False)
        Incident.objects.create(
            monitor=self.monitor,
            started_at=self.now - timedelta(hours=5, minutes=30),
            detected_at=self.now - timedelta(hours=5),
            resolved_at=self.now - timedelta(hours=5, minutes=10),
        )
        buckets = stats.hourly_buckets([self.monitor.pk], now=self.now)[self.monitor.pk]
        self.assertEqual(len(buckets), 24)
        self.assertEqual((buckets[-1].total, buckets[-1].successes, buckets[-1].avg_ms), (2, 2, 200))
        self.assertEqual(buckets[-1].level, "ok")
        self.assertEqual(buckets[-2].level, "degraded")
        self.assertEqual(buckets[-6].level, "bad")
        self.assertEqual(buckets[0].level, "none")

    def test_latency_series_percentiles_and_outages(self):
        for i, ms in enumerate([100, 200, 300, 400]):
            self.add(2 + i, ms=ms)
        self.add(7, success=False)
        Incident.objects.create(
            monitor=self.monitor, started_at=self.now - timedelta(hours=30), detected_at=self.now - timedelta(hours=30)
        )
        series = stats.latency_series(self.monitor, "24h", now=self.now)
        self.assertEqual(len(series.buckets), 48)
        self.assertEqual(series.checks, 5)
        self.assertEqual(series.failures, 1)
        self.assertEqual(series.p50_ms, 250)
        # The open incident started before the window, so it is clipped to the window start.
        self.assertEqual(series.outages[0][0], series.start)
        self.assertEqual(stats.latency_series(self.monitor, "bogus", now=self.now).range_key, "24h")

    def test_daily_uptime_and_periods(self):
        self.add(30)
        self.add(60 * 24 * 3, success=False)
        days = stats.daily_uptime(self.monitor, now=self.now)
        self.assertEqual(len(days), 90)
        self.assertEqual(days[-1].total, 1)
        self.assertEqual(sum(d.total for d in days), 2)
        periods = {p["key"]: p for p in stats.uptime_periods(self.monitor, now=self.now)}
        self.assertEqual(periods["24h"]["uptime"], 100.0)
        self.assertEqual(periods["7d"]["failures"], 1)


class ChartMarkupTests(TestCase):
    def test_all_charts_are_well_formed_svg_with_accessible_labels(self):
        monitor = create_monitor(current_state="UP", latency_baseline_ms=120, latency_baseline_p95_ms=180)
        now = timezone.now()
        for minutes in range(0, 600, 5):
            CheckResult.objects.create(
                monitor=monitor, checked_at=now - timedelta(minutes=minutes), success=minutes != 50, response_time_ms=120
            )
        monitor.last_response_time_ms = 130
        hourly = stats.hourly_buckets([monitor.pk])[monitor.pk]
        series = stats.latency_series(monitor, "24h")
        rendered = [
            charts.hourly_strip(hourly),
            charts.daily_strip(stats.daily_uptime(monitor)),
            charts.sparkline([b.avg_ms for b in hourly]),
            charts.sparkline([None] * 24),
            charts.gauge(stats.gauge_scale(monitor)),
            charts.latency_chart(series, threshold_ms=500),
            charts.latency_chart(series, compact=True, width=380),
        ]
        for markup in rendered:
            root = svg_ok(markup)
            self.assertTrue(root.get("aria-label"))
            self.assertNotIn("style=", str(markup))  # CSP forbids inline styles

    def test_chart_on_empty_history_says_so(self):
        monitor = create_monitor()
        markup = charts.latency_chart(stats.latency_series(monitor, "7d"))
        svg_ok(markup)
        self.assertIn("No successful checks in this period", markup)


PUBLIC_DNS = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


class _FakeSSL:
    def __init__(self, not_after):
        self.not_after = not_after

    def getpeercert(self):
        return {"notAfter": self.not_after}


class _FakeStream:
    def __init__(self, not_after):
        self.ssl = _FakeSSL(not_after) if not_after else None

    def get_extra_info(self, name):
        return self.ssl if name == "ssl_object" else None


class StubMonitor:
    url = "https://example.com/"
    timeout_seconds = 10
    expected_status_min = 200
    expected_status_max = 399
    follow_redirects = True


class CertificateCaptureTests(SimpleTestCase):
    def run_check(self, handler):
        client = httpx.Client(transport=httpx.MockTransport(handler))
        with patch("monitoring.services.checker.httpx.Client", return_value=client), patch(
            "monitoring.services.url_safety.socket.getaddrinfo", return_value=PUBLIC_DNS
        ):
            return check_http_monitor(StubMonitor())

    def test_soonest_expiry_across_redirect_hops_is_reported(self):
        def handler(request):
            if request.url.host == "example.com":
                return httpx.Response(
                    301,
                    headers={"location": "https://www.example.com/"},
                    request=request,
                    extensions={"network_stream": _FakeStream("Mar 10 12:00:00 2031 GMT")},
                )
            return httpx.Response(
                200, request=request, extensions={"network_stream": _FakeStream("Jan  2 08:30:00 2031 GMT")}
            )

        outcome = self.run_check(handler)
        self.assertTrue(outcome.success)
        self.assertEqual(outcome.tls_expires_at, datetime(2031, 1, 2, 8, 30, tzinfo=UTC))
        self.assertEqual(outcome.tls_host, "www.example.com")

    def test_missing_tls_information_is_harmless(self):
        outcome = self.run_check(lambda request: httpx.Response(200, request=request))
        self.assertTrue(outcome.success)
        self.assertIsNone(outcome.tls_expires_at)

    def test_unreadable_certificate_never_fails_the_check(self):
        broken = _FakeStream("not a date")
        outcome = self.run_check(
            lambda request: httpx.Response(200, request=request, extensions={"network_stream": broken})
        )
        self.assertTrue(outcome.success)
        self.assertIsNone(outcome.tls_expires_at)


class DashboardViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("owner", password="test-password")
        force_otp_login(self.client, self.user)

    def test_dashboard_renders_strips_sparklines_and_warning_badges(self):
        monitor = create_monitor(current_state="UP", last_response_time_ms=140)
        CheckResult.objects.create(monitor=monitor, checked_at=timezone.now(), success=True, response_time_ms=140)
        MonitorWarning.objects.create(monitor=monitor, kind="SLOW_RESPONSE", opened_at=timezone.now(), detail="slow")
        response = self.client.get(reverse("monitoring:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="status-strip"')
        self.assertContains(response, 'class="sparkline"')
        self.assertContains(response, ">SLOW</span>")
        self.assertContains(response, 'data-autorefresh="60"')
        self.assertEqual(response.context["warning_count"], 1)

    def test_detail_renders_gauge_chart_and_range_tabs(self):
        monitor = create_monitor(current_state="UP", tls_expires_at=timezone.now() + timedelta(days=40), tls_host="example.com")
        CheckResult.objects.create(monitor=monitor, checked_at=timezone.now(), success=True, response_time_ms=140)
        for range_key in ("24h", "7d", "30d", "nonsense"):
            response = self.client.get(reverse("monitoring:monitor_detail", args=[monitor.pk]), {"range": range_key})
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, 'class="gauge"')
            self.assertContains(response, "latency-chart-wide")
            self.assertContains(response, "39 days left")

    def test_form_saves_slow_alert_settings(self):
        monitor = create_monitor()
        response = self.client.post(
            reverse("monitoring:monitor_edit", args=[monitor.pk]),
            {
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
                "slow_threshold_ms": 900,
            },
        )
        self.assertEqual(response.status_code, 302)
        monitor.refresh_from_db()
        self.assertEqual(monitor.slow_threshold_ms, 900)
        self.assertFalse(monitor.slow_alerts_enabled)
