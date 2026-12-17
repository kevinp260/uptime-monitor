from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from monitoring.models import CheckResult, Incident, Monitor
from monitoring.services.widget_status import CACHE_KEY, build_widget_status
from monitoring.tests.factories import create_monitor, force_otp_login


URL = "/api/widget-status"


class WidgetStatusTests(TestCase):
    def setUp(self):
        cache.delete(CACHE_KEY)
        self.now = timezone.now()

    def labelled(self, label="App 1", **overrides):
        values = {
            "name": "Secret client",
            "url": "https://secret-client.example/healthz",
            "widget_label": label,
            "current_state": Monitor.State.UP,
            "last_checked_at": self.now,
            "last_response_time_ms": 240,
        }
        return create_monitor(**{**values, **overrides})

    def row(self):
        (row,) = build_widget_status(now=self.now)["monitors"]
        return row

    def test_public_without_login_and_sets_no_cookie(self):
        self.labelled()
        response = self.client.get(URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertFalse(response.cookies)
        self.assertEqual(response.json()["monitors"][0]["label"], "App 1")

    def test_read_only(self):
        for method in (self.client.post, self.client.put, self.client.patch, self.client.delete):
            self.assertEqual(method(URL).status_code, 405)

    def test_monitors_are_hidden_until_they_get_a_label(self):
        create_monitor()
        self.assertEqual(self.client.get(URL).json()["monitors"], [])

    def test_exposes_only_the_agreed_fields(self):
        monitor = self.labelled(
            current_state=Monitor.State.DOWN,
            last_status_code=502,
            last_error="secret error on 10.0.0.5",
            tls_host="secret-client.example",
            tls_expires_at=self.now + timedelta(days=12, hours=1),
            keyword_present="secret keyword",
        )
        Incident.objects.create(
            monitor=monitor,
            started_at=self.now,
            detected_at=self.now,
            initial_error_message="secret error",
            detected_from="Secret VPS",
        )
        response = self.client.get(URL)
        # A new key here is a new public fact: see docs/decisions/0001-public-widget-status.md.
        self.assertEqual(set(response.json()), {"schema_version", "generated_at", "monitors"})
        self.assertEqual(
            set(response.json()["monitors"][0]),
            {
                "label",
                "state",
                "stale",
                "down_since",
                "last_outage_at",
                "response_ms",
                "uptime_24h",
                "ssl_days",
                "hourly_ms",
            },
        )
        self.assertNotIn("secret", response.content.decode().lower())

    def test_healthy_monitor(self):
        monitor = self.labelled(tls_expires_at=self.now + timedelta(days=12, hours=1))
        for success, ms in ((True, 200), (True, 300), (False, 9000), (True, 250)):
            CheckResult.objects.create(monitor=monitor, checked_at=self.now, success=success, response_time_ms=ms)
        ended = self.now - timedelta(days=3)
        Incident.objects.create(monitor=monitor, started_at=ended, detected_at=ended, resolved_at=ended)

        row = self.row()

        self.assertEqual(row["state"], "UP")
        self.assertFalse(row["stale"])
        self.assertEqual(row["response_ms"], 240)
        self.assertEqual(row["uptime_24h"], 75.0)
        self.assertEqual(row["ssl_days"], 12)
        self.assertIsNone(row["down_since"])
        self.assertEqual(row["last_outage_at"], ended.isoformat(timespec="seconds"))
        self.assertEqual(len(row["hourly_ms"]), 24)
        self.assertEqual(row["hourly_ms"][-1], 250)
        self.assertEqual(row["hourly_ms"][:-1], [None] * 23)

    def test_down_monitor_reports_since_when_and_no_response_time(self):
        started = self.now - timedelta(minutes=10)
        monitor = self.labelled(current_state=Monitor.State.DOWN, last_error="HTTP 502", last_response_time_ms=3)
        Incident.objects.create(monitor=monitor, started_at=started, detected_at=self.now)

        row = self.row()

        self.assertEqual(row["state"], "DOWN")
        self.assertEqual(row["down_since"], started.isoformat(timespec="seconds"))
        self.assertIsNone(row["response_ms"])

    def test_new_monitor_without_any_history(self):
        self.labelled(current_state=Monitor.State.UNKNOWN, last_checked_at=None, last_response_time_ms=None)
        row = self.row()
        self.assertEqual(row["state"], "UNKNOWN")
        self.assertFalse(row["stale"])
        self.assertIsNone(row["uptime_24h"])
        self.assertIsNone(row["ssl_days"])
        self.assertIsNone(row["last_outage_at"])

    def test_up_is_marked_stale_when_checks_stopped_running(self):
        self.labelled(last_checked_at=self.now - timedelta(hours=1))
        self.assertTrue(self.row()["stale"])

    def test_disabled_monitor_is_paused_not_stale(self):
        self.labelled(enabled=False, last_checked_at=self.now - timedelta(days=5))
        row = self.row()
        self.assertEqual(row["state"], "PAUSED")
        self.assertFalse(row["stale"])

    def test_problems_come_first(self):
        self.labelled("b up")
        self.labelled("A up")
        self.labelled("paused", enabled=False)
        self.labelled("new", current_state=Monitor.State.UNKNOWN)
        self.labelled("down", current_state=Monitor.State.DOWN)
        labels = [row["label"] for row in build_widget_status(now=self.now)["monitors"]]
        self.assertEqual(labels, ["down", "new", "A up", "b up", "paused"])

    def test_query_count_does_not_grow_with_monitors(self):
        for number in range(5):
            self.labelled(f"App {number}")
        with self.assertNumQueries(3):  # monitors, hourly checks, incident spans
            build_widget_status(now=self.now)

    def test_repeated_requests_are_served_from_the_cache(self):
        self.labelled()
        with patch("monitoring.services.widget_status.build_widget_status", wraps=build_widget_status) as build:
            self.assertEqual(self.client.get(URL).json(), self.client.get(URL).json())
        self.assertEqual(build.call_count, 1)

    def test_label_is_set_and_cleared_in_the_monitor_form(self):
        force_otp_login(self.client, get_user_model().objects.create_user("owner", password="test-password"))
        monitor = create_monitor()
        url = reverse("monitoring:monitor_edit", args=[monitor.pk])
        data = {
            "name": "Example",
            "url": "https://example.com/healthz",
            "enabled": "on",
            "interval_seconds": "300",
            "timeout_seconds": "10",
            "failure_threshold": "2",
            "recovery_threshold": "1",
            "expected_status_min": "200",
            "expected_status_max": "399",
            "follow_redirects": "on",
        }
        self.assertContains(self.client.get(url), "Name on the widget")
        self.client.post(url, {**data, "widget_label": "  App 1  "})
        monitor.refresh_from_db()
        self.assertEqual(monitor.widget_label, "App 1")
        self.client.post(url, {**data, "widget_label": "   "})
        monitor.refresh_from_db()
        self.assertEqual(monitor.widget_label, "")
