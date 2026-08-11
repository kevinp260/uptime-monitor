import uuid
from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings

from monitoring.models import Incident, NotificationEvent
from monitoring.services.checker import CheckOutcome
from monitoring.services.state_machine import record_check_outcome
from monitoring.tasks import send_notification_event
from monitoring.tests.factories import create_monitor


class NotificationTests(TestCase):
    def make_down_event(self):
        monitor = create_monitor(current_state="UP", failure_threshold=1)
        record_check_outcome(
            monitor.pk,
            uuid.uuid4(),
            CheckOutcome(False, 502, 184, "HTTP_ERROR", "HTTP 502 Bad Gateway", monitor.url),
        )
        return monitor, NotificationEvent.objects.get()

    @override_settings(
        EMAIL_ENABLED=True,
        ALERT_EMAIL_TO=["owner@example.com"],
        DEFAULT_FROM_EMAIL="monitor@example.com",
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    def test_down_email_is_sent_once_and_timestamped(self):
        monitor, event = self.make_down_event()
        result = send_notification_event.run(event.pk)
        self.assertEqual(result["status"], "sent")
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("[DOWN] Example", mail.outbox[0].subject)
        self.assertIn("HTTP 502 Bad Gateway", mail.outbox[0].body)
        incident = Incident.objects.get()
        self.assertIsNotNone(incident.down_alert_sent_at)
        self.assertEqual(send_notification_event.run(event.pk)["status"], "skipped")
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(
        EMAIL_ENABLED=True,
        ALERT_EMAIL_TO=["owner@example.com"],
        DEFAULT_FROM_EMAIL="monitor@example.com",
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    def test_recovery_email_is_sent_and_timestamped(self):
        monitor, down_event = self.make_down_event()
        send_notification_event.run(down_event.pk)
        record_check_outcome(
            monitor.pk,
            uuid.uuid4(),
            CheckOutcome(True, 200, 132, final_url=monitor.url),
        )
        recovery_event = NotificationEvent.objects.get(event_type=NotificationEvent.EventType.RECOVERY)
        result = send_notification_event.run(recovery_event.pk)
        self.assertEqual(result["status"], "sent")
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[1].subject, "[RECOVERED] Example")
        self.assertIn("Downtime: approximately", mail.outbox[1].body)
        self.assertIsNotNone(Incident.objects.get().recovery_alert_sent_at)

    def test_delivery_failure_keeps_monitor_state_and_event_retryable(self):
        monitor, event = self.make_down_event()
        with self.assertLogs("monitoring.tasks", level="ERROR") as captured:
            with patch(
                "monitoring.tasks.EmailNotificationProvider.send_down_alert",
                side_effect=RuntimeError("SMTP unavailable"),
            ):
                result = send_notification_event.run(event.pk)
        monitor.refresh_from_db()
        event.refresh_from_db()
        self.assertIn("notification failed", "\n".join(captured.output))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(monitor.current_state, "DOWN")
        self.assertEqual(event.status, NotificationEvent.Status.FAILED)
        self.assertIn("SMTP unavailable", event.error_message)
        self.assertIsNone(Incident.objects.get().down_alert_sent_at)
