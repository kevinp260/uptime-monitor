import uuid
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from monitoring.models import CheckResult, Monitor
from monitoring.services.checker import CheckOutcome
from monitoring.tasks import check_monitor, cleanup_old_check_results
from monitoring.tests.alerting import email_alerts
from monitoring.tests.factories import create_monitor


class CheckTaskTests(TestCase):
    def test_disabled_monitor_is_skipped_without_result(self):
        monitor = create_monitor(enabled=False)
        result = check_monitor.run(monitor.pk, str(uuid.uuid4()))
        self.assertEqual(result["status"], "skipped")
        self.assertFalse(CheckResult.objects.exists())

    def test_internal_checker_crash_does_not_mark_target_down(self):
        monitor = create_monitor(current_state=Monitor.State.UP, failure_threshold=1)
        with self.assertLogs("monitoring.tasks", level="ERROR") as captured:
            with patch("monitoring.tasks.check_http_monitor", side_effect=RuntimeError("checker bug")):
                with self.assertRaisesMessage(RuntimeError, "checker bug"):
                    check_monitor.run(monitor.pk, str(uuid.uuid4()))
        monitor.refresh_from_db()
        self.assertIn("monitoring system internal failure", "\n".join(captured.output))
        self.assertEqual(monitor.current_state, Monitor.State.UP)
        self.assertEqual(monitor.consecutive_failures, 0)
        self.assertIsNone(monitor.check_lock_until)
        self.assertIsNone(monitor.check_lock_token)
        self.assertFalse(CheckResult.objects.exists())

    @email_alerts
    def test_real_failure_updates_state_and_enqueues_persisted_event(self):
        monitor = create_monitor(current_state=Monitor.State.UP, failure_threshold=1)
        outcome = CheckOutcome(False, 502, 100, "HTTP_ERROR", "HTTP 502 Bad Gateway", monitor.url)
        with (
            patch("monitoring.tasks.check_http_monitor", return_value=outcome),
            patch("kvn_notify.tasks.send_deliveries.delay") as notify,
            self.captureOnCommitCallbacks(execute=True),
        ):
            result = check_monitor.run(monitor.pk, str(uuid.uuid4()))
        monitor.refresh_from_db()
        self.assertEqual(result["state"], Monitor.State.DOWN)
        self.assertEqual(monitor.current_state, Monitor.State.DOWN)
        notify.assert_called_once()


class RetentionTaskTests(TestCase):
    @override_settings(CHECK_RESULT_RETENTION_DAYS=90)
    def test_cleanup_deletes_only_old_check_results(self):
        monitor = create_monitor()
        old = CheckResult.objects.create(
            monitor=monitor,
            checked_at=timezone.now() - timedelta(days=91),
            success=True,
            status_code=200,
        )
        recent = CheckResult.objects.create(
            monitor=monitor,
            checked_at=timezone.now() - timedelta(days=89),
            success=True,
            status_code=200,
        )
        cleanup_old_check_results.run()
        self.assertFalse(CheckResult.objects.filter(pk=old.pk).exists())
        self.assertTrue(CheckResult.objects.filter(pk=recent.pk).exists())
