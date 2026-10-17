import uuid
from datetime import timedelta
from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from kvn_notify.models import Delivery
from monitoring.models import CheckResult, MonitorWarning
from monitoring.services.checker import CheckOutcome
from monitoring.services.health_warnings import evaluate_health_warnings
from monitoring.tasks import check_monitor
from monitoring.tests.alerting import WARNING, WARNING_CLEARED, alert_types, alerts, email_alerts, send_queued_alerts
from monitoring.tests.factories import create_monitor


EMAIL = dict(
    EMAIL_ENABLED=True,
    ALERT_EMAIL_TO=["owner@example.com"],
    DEFAULT_FROM_EMAIL="monitor@example.com",
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)


def healthy(ms=120, tls_days=None, now=None):
    now = now or timezone.now()
    return CheckOutcome(
        True,
        200,
        ms,
        final_url="https://example.com/",
        tls_expires_at=now + timedelta(days=tls_days) if tls_days is not None else None,
        tls_host="example.com" if tls_days is not None else "",
    )


def add_checks(monitor, times_ms, *, end=None, step=timedelta(minutes=5), success=True):
    """Insert checks ending at ``end`` (newest last)."""
    end = end or timezone.now()
    rows = []
    for i, ms in enumerate(times_ms):
        rows.append(
            CheckResult(
                monitor=monitor,
                checked_at=end - step * (len(times_ms) - 1 - i),
                success=success,
                status_code=200 if success else 502,
                response_time_ms=ms,
            )
        )
    CheckResult.objects.bulk_create(rows)


@email_alerts
@override_settings(SSL_EXPIRY_WARNING_DAYS=14, WEB_PUSH_ENABLED=False)
class CertificateExpiryTests(TestCase):
    def setUp(self):
        self.monitor = create_monitor(current_state="UP", slow_alerts_enabled=False)

    def test_far_expiry_is_recorded_without_a_warning(self):
        self.assertEqual(evaluate_health_warnings(self.monitor.pk, healthy(tls_days=60)), [])
        self.monitor.refresh_from_db()
        self.assertEqual(self.monitor.tls_host, "example.com")
        self.assertIsNotNone(self.monitor.tls_expires_at)
        self.assertFalse(MonitorWarning.objects.exists())

    def test_expiring_certificate_warns_once(self):
        first = evaluate_health_warnings(self.monitor.pk, healthy(tls_days=9))
        self.assertEqual(first, [WARNING])
        self.assertEqual(alerts(WARNING).get().data, {"warning_id": MonitorWarning.objects.get().pk})
        warning = MonitorWarning.objects.get()
        self.assertEqual(warning.kind, MonitorWarning.Kind.SSL_EXPIRY)
        self.assertIn("expires in 8 days", warning.detail)  # 9 days minus a moment rounds down

        self.assertEqual(evaluate_health_warnings(self.monitor.pk, healthy(tls_days=8)), [])
        self.assertEqual(MonitorWarning.objects.count(), 1)
        self.assertEqual(alerts().count(), 1)

    def test_renewal_clears_the_warning_and_notifies(self):
        evaluate_health_warnings(self.monitor.pk, healthy(tls_days=5))
        cleared = evaluate_health_warnings(self.monitor.pk, healthy(tls_days=89))
        self.assertEqual(cleared, [WARNING_CLEARED])
        warning = MonitorWarning.objects.get()
        self.assertIsNotNone(warning.resolved_at)

    def test_switch_to_plain_http_closes_warning_quietly(self):
        evaluate_health_warnings(self.monitor.pk, healthy(tls_days=5))
        self.assertEqual(evaluate_health_warnings(self.monitor.pk, healthy(tls_days=None)), [])
        self.assertIsNotNone(MonitorWarning.objects.get().resolved_at)
        self.monitor.refresh_from_db()
        self.assertIsNone(self.monitor.tls_expires_at)

    def test_failed_checks_never_touch_warnings(self):
        failed = CheckOutcome(False, None, 50, "TLS_ERROR", "TLS certificate or handshake validation failed")
        self.assertEqual(evaluate_health_warnings(self.monitor.pk, failed), [])
        self.assertFalse(MonitorWarning.objects.exists())

    def test_expiry_and_renewal_emails(self):
        evaluate_health_warnings(self.monitor.pk, healthy(tls_days=6))
        self.assertEqual(send_queued_alerts().sent, 1)
        self.assertTrue(mail.outbox[0].subject.startswith("[SSL EXPIRING] Example — "))
        self.assertIn("Certificate host: example.com", mail.outbox[0].body)
        evaluate_health_warnings(self.monitor.pk, healthy(tls_days=90))
        send_queued_alerts()
        self.assertEqual(mail.outbox[1].subject, "[SSL RENEWED] Example")
        # Nothing is sent twice.
        self.assertEqual(send_queued_alerts().processed, 0)
        self.assertEqual(len(mail.outbox), 2)


@override_settings(
    SLOW_RESPONSE_WINDOW=5, SLOW_RESPONSE_FACTOR=3, SLOW_RESPONSE_MIN_MS=300, WEB_PUSH_ENABLED=False
)
class SlowResponseTests(TestCase):
    def setUp(self):
        self.monitor = create_monitor(current_state="UP")
        # Two days of ~100 ms history, older than the excluded most-recent hour.
        add_checks(self.monitor, [90, 100, 110] * 40, end=timezone.now() - timedelta(hours=2))
        self.window_end = timezone.now() - timedelta(minutes=50)

    def run_window(self, times_ms):
        """Append a window of checks strictly after the previous one, then evaluate."""
        self.window_end += timedelta(minutes=5)
        add_checks(self.monitor, times_ms, end=self.window_end, step=timedelta(seconds=30))
        return evaluate_health_warnings(self.monitor.pk, healthy(ms=times_ms[-1]))

    def test_baseline_is_learned_and_threshold_is_automatic(self):
        self.run_window([100] * 5)
        self.monitor.refresh_from_db()
        self.assertEqual(self.monitor.latency_baseline_ms, 100)
        self.assertIsNotNone(self.monitor.latency_baseline_at)
        self.assertFalse(MonitorWarning.objects.exists())

    def test_sustained_slowdown_opens_one_warning(self):
        events = self.run_window([500, 650, 700, 640, 610])
        self.assertEqual(len(events), 1)
        warning = MonitorWarning.objects.get()
        self.assertEqual(warning.kind, MonitorWarning.Kind.SLOW_RESPONSE)
        self.assertEqual(warning.observed_ms, 640)
        self.assertEqual(warning.threshold_ms, 300)  # max(3 x 100, p95 110, min 300)
        self.assertEqual(warning.baseline_ms, 100)
        self.assertEqual(self.run_window([700] * 5), [])
        self.assertEqual(MonitorWarning.objects.count(), 1)
        self.assertEqual(MonitorWarning.objects.get().observed_ms, 700)

    def test_single_spike_does_not_alert(self):
        self.assertEqual(self.run_window([100, 110, 2500, 105, 95]), [])
        self.assertFalse(MonitorWarning.objects.exists())

    def test_recovery_needs_to_drop_well_below_threshold(self):
        self.run_window([800] * 5)
        self.assertEqual(self.run_window([280] * 5), [])  # under 300 but above 80% of it: no flapping
        self.assertIsNone(MonitorWarning.objects.get().resolved_at)
        cleared = self.run_window([120] * 5)
        self.assertEqual(len(cleared), 1)
        self.assertIsNotNone(MonitorWarning.objects.get().resolved_at)

    def test_window_with_failures_is_left_to_outage_logic(self):
        add_checks(self.monitor, [900, 900], end=timezone.now() - timedelta(seconds=40), step=timedelta(seconds=10))
        add_checks(self.monitor, [None], end=timezone.now() - timedelta(seconds=20), success=False)
        add_checks(self.monitor, [900, 900], end=timezone.now(), step=timedelta(seconds=5))
        self.assertEqual(evaluate_health_warnings(self.monitor.pk, healthy(ms=900)), [])
        self.assertFalse(MonitorWarning.objects.exists())

    def test_not_enough_history_means_no_automatic_alert(self):
        fresh = create_monitor(name="Fresh", current_state="UP")
        add_checks(fresh, [5000] * 6)
        self.assertEqual(evaluate_health_warnings(fresh.pk, healthy(ms=5000)), [])
        fresh.refresh_from_db()
        self.assertIsNone(fresh.latency_baseline_ms)

    def test_custom_threshold_works_without_history(self):
        fresh = create_monitor(name="Fresh", current_state="UP", slow_threshold_ms=1000)
        add_checks(fresh, [1500] * 5)
        self.assertEqual(len(evaluate_health_warnings(fresh.pk, healthy(ms=1500))), 1)
        self.assertEqual(MonitorWarning.objects.get(monitor=fresh).threshold_ms, 1000)

    def test_disabling_slow_alerts_closes_warning_quietly(self):
        self.run_window([900] * 5)
        self.monitor.slow_alerts_enabled = False
        self.monitor.save(update_fields=["slow_alerts_enabled"])
        self.assertEqual(self.run_window([900] * 5), [])
        self.assertIsNotNone(MonitorWarning.objects.get().resolved_at)

    @email_alerts
    def test_slow_and_recovered_emails(self):
        self.assertEqual(self.run_window([900] * 5), [WARNING])
        send_queued_alerts()
        self.assertEqual(mail.outbox[0].subject, "[SLOW] Example — 900 ms")
        self.assertIn("Usual (7-day median): 100 ms", mail.outbox[0].body)
        self.assertEqual(self.run_window([100] * 5), [WARNING_CLEARED])
        send_queued_alerts()
        self.assertEqual(mail.outbox[1].subject, "[SPEED NORMAL] Example")


@email_alerts
@override_settings(WEB_PUSH_ENABLED=False)
class TaskIntegrationTests(TestCase):
    def test_check_task_queues_warning_notifications(self):
        monitor = create_monitor(current_state="UP")
        with (
            patch("monitoring.tasks.check_http_monitor", return_value=healthy(tls_days=3)),
            patch("kvn_notify.tasks.send_deliveries.delay") as delay,
            self.captureOnCommitCallbacks(execute=True),
        ):
            check_monitor.run(monitor.pk, str(uuid.uuid4()))
        delay.assert_called_once()
        self.assertEqual(alert_types(), [WARNING])
        self.assertEqual(MonitorWarning.objects.get().kind, MonitorWarning.Kind.SSL_EXPIRY)

    def test_warning_evaluation_errors_never_break_checks(self):
        monitor = create_monitor(current_state="UP")
        with patch("monitoring.tasks.check_http_monitor", return_value=healthy()), patch(
            "monitoring.tasks.evaluate_health_warnings", side_effect=RuntimeError("boom")
        ):
            result = check_monitor.run(monitor.pk, str(uuid.uuid4()))
        self.assertEqual(result["state"], "UP")
        self.assertEqual(CheckResult.objects.count(), 1)

    def test_web_push_failure_falls_back_to_email_for_warnings(self):
        from django.conf import settings
        from django.contrib.auth import get_user_model
        from pywebpush import WebPushException

        from kvn_notify.models import PushSubscription

        user = get_user_model().objects.create_user("owner")
        PushSubscription.objects.create(user=user, endpoint="https://push.example.test/x", p256dh="k", auth="a")
        monitor = create_monitor(current_state="UP")
        push_on = {**settings.KVN_NOTIFY, "VAPID_PRIVATE_KEY": "x", "VAPID_SUBJECT": "mailto:a@b.c",
                   "VALIDATE_PUSH_ENDPOINTS": False}
        failed = WebPushException("server error", response=type("R", (), {"status_code": 403, "text": ""})())
        with override_settings(WEB_PUSH_ENABLED=True, KVN_NOTIFY=push_on), patch("pywebpush.webpush", side_effect=failed):
            evaluate_health_warnings(monitor.pk, healthy(tls_days=2))
            send_queued_alerts()
            send_queued_alerts()
        self.assertEqual([m.to for m in mail.outbox], [["owner@example.com"]])
        self.assertTrue(mail.outbox[0].subject.startswith("[SSL EXPIRING]"))


@override_settings(
    SLOW_RESPONSE_WINDOW=5, SLOW_RESPONSE_FACTOR=3, SLOW_RESPONSE_MIN_MS=300, WEB_PUSH_ENABLED=False, **EMAIL
)
class SettingsChangeTests(TestCase):
    """Regression tests from code review: warnings must follow settings changes."""

    def setUp(self):
        from django.contrib.auth import get_user_model

        from monitoring.tests.factories import force_otp_login

        self.monitor = create_monitor(current_state="UP")
        add_checks(self.monitor, [90, 100, 110] * 40, end=timezone.now() - timedelta(hours=2))
        self.user = get_user_model().objects.create_user("owner", password="pw")
        force_otp_login(self.client, self.user)

    def edit(self, **changes):
        from django.urls import reverse

        data = {
            "name": "Example",
            "url": self.monitor.url,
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
        data.update(changes)
        data = {k: v for k, v in data.items() if v is not None}
        response = self.client.post(reverse("monitoring:monitor_edit", args=[self.monitor.pk]), data)
        self.assertEqual(response.status_code, 302)
        self.monitor.refresh_from_db()

    def open_slow_warning(self):
        add_checks(self.monitor, [900] * 5, end=timezone.now() - timedelta(minutes=1), step=timedelta(seconds=10))
        self.assertEqual(evaluate_health_warnings(self.monitor.pk, healthy(ms=900)), [WARNING])
        return MonitorWarning.objects.get(), Delivery.objects.get(notification__type=WARNING)

    def test_new_url_gets_a_fresh_speed_baseline(self):
        evaluate_health_warnings(self.monitor.pk, healthy(ms=100))
        self.monitor.refresh_from_db()
        self.assertEqual(self.monitor.latency_baseline_ms, 100)

        self.edit(url="https://slower.example.com/")  # a different service, normally ~1 s
        self.assertIsNotNone(self.monitor.baseline_reset_at)
        self.assertIsNone(self.monitor.latency_baseline_ms)
        add_checks(self.monitor, [1000] * 5, end=timezone.now(), step=timedelta(seconds=10))
        self.assertEqual(evaluate_health_warnings(self.monitor.pk, healthy(ms=1000)), [])
        self.assertFalse(MonitorWarning.objects.exists())  # not compared with the old 100 ms

    def test_turning_slow_alerts_off_closes_the_warning_and_cancels_its_alert(self):
        warning, delivery = self.open_slow_warning()
        self.edit(slow_alerts_enabled=None)
        warning.refresh_from_db()
        delivery.refresh_from_db()
        self.assertIsNotNone(warning.resolved_at)
        self.assertEqual(delivery.status, Delivery.Status.CANCELLED)
        self.assertEqual(send_queued_alerts().processed, 0)
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(alerts(WARNING_CLEARED).exists())

    def test_disabling_the_monitor_closes_all_its_warnings(self):
        from django.urls import reverse

        warning, _ = self.open_slow_warning()
        self.client.post(reverse("monitoring:monitor_toggle", args=[self.monitor.pk]))
        warning.refresh_from_db()
        self.assertIsNotNone(warning.resolved_at)

    def test_stale_opening_alert_is_not_sent(self):
        warning, delivery = self.open_slow_warning()
        # Fast again before the opening alert went out (e.g. while email was failing).
        add_checks(self.monitor, [100] * 5, end=timezone.now(), step=timedelta(seconds=5))
        self.assertEqual(evaluate_health_warnings(self.monitor.pk, healthy(ms=100)), [WARNING_CLEARED])
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, Delivery.Status.CANCELLED)
        send_queued_alerts()
        self.assertEqual([m.subject for m in mail.outbox], ["[SPEED NORMAL] Example"])
