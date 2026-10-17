import smtplib
import uuid
from unittest.mock import patch

from django.core import mail
from django.test import TestCase

from kvn_notify.models import Delivery
from monitoring.models import Incident
from monitoring.services.checker import CheckOutcome
from monitoring.services.state_machine import record_check_outcome
from monitoring.tests.alerting import DOWN, alerts, email_alerts, send_queued_alerts
from monitoring.tests.factories import create_monitor


@email_alerts
class NotificationTests(TestCase):
    def make_down(self):
        monitor = create_monitor(current_state="UP", failure_threshold=1)
        record_check_outcome(
            monitor.pk,
            uuid.uuid4(),
            CheckOutcome(False, 502, 184, "HTTP_ERROR", "HTTP 502 Bad Gateway", monitor.url),
        )
        return monitor

    def test_down_email_is_sent_once_and_timestamped(self):
        self.make_down()
        self.assertEqual(send_queued_alerts().sent, 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["owner@example.com"])
        self.assertEqual(mail.outbox[0].subject, "[DOWN] Example — HTTP 502")
        self.assertIn("Error: HTTP 502 Bad Gateway", mail.outbox[0].body)
        self.assertIn("Confirmed failures: 1", mail.outbox[0].body)
        self.assertEqual(mail.outbox[0].alternatives[0][1], "text/html")
        incident = Incident.objects.get()
        self.assertIsNotNone(incident.down_alert_sent_at)
        self.assertEqual(send_queued_alerts().processed, 0)
        self.assertEqual(len(mail.outbox), 1)

    def test_recovery_email_is_sent_and_timestamped(self):
        monitor = self.make_down()
        send_queued_alerts()
        record_check_outcome(monitor.pk, uuid.uuid4(), CheckOutcome(True, 200, 132, final_url=monitor.url))
        send_queued_alerts()
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[1].subject, "[RECOVERED] Example")
        self.assertIn("Downtime: approximately", mail.outbox[1].body)
        self.assertIn("HTTP status: 200", mail.outbox[1].body)
        self.assertIsNotNone(Incident.objects.get().recovery_alert_sent_at)

    def test_delivery_failure_keeps_monitor_state_and_alert_retryable(self):
        monitor = self.make_down()
        with patch(
            "django.core.mail.EmailMultiAlternatives.send",
            side_effect=smtplib.SMTPServerDisconnected("SMTP unavailable"),
        ):
            stats = send_queued_alerts()
        monitor.refresh_from_db()
        delivery = Delivery.objects.get(notification__type=DOWN)
        self.assertEqual(stats.retried, 1)
        self.assertEqual(monitor.current_state, "DOWN")
        self.assertEqual(delivery.status, Delivery.Status.PENDING)
        self.assertIn("SMTP unavailable", delivery.last_error)
        self.assertIsNone(Incident.objects.get().down_alert_sent_at)

    def test_no_alert_when_no_channel_is_configured(self):
        with self.settings(EMAIL_ENABLED=False, WEB_PUSH_ENABLED=False):
            with self.assertLogs("monitoring.alerts", level="WARNING"):
                self.make_down()
        self.assertFalse(alerts().exists())
