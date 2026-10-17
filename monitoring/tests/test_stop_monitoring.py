import importlib
import uuid
from unittest.mock import MagicMock
from datetime import timedelta

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from monitoring.forms import MonitorForm
from kvn_notify.models import Delivery
from monitoring.models import CheckResult, Incident, LocationStatus, Monitor
from monitoring.services.state_machine import record_check_outcome, stop_monitoring
from monitoring.tests.alerting import DOWN, RECOVERED, alerts, email_alerts, send_queued_alerts
from monitoring.tests.factories import create_monitor, force_otp_login
from monitoring.tests.test_state_machine import failed, healthy


def make_down(monitor):
    """Two failures with the default threshold: DOWN, one open incident, one DOWN event."""
    start = timezone.now() - timedelta(minutes=10)
    record_check_outcome(monitor.pk, uuid.uuid4(), failed(), checked_at=start)
    record_check_outcome(monitor.pk, uuid.uuid4(), failed(), checked_at=start + timedelta(minutes=5))
    monitor.refresh_from_db()
    assert monitor.current_state == Monitor.State.DOWN
    return Incident.objects.get(monitor=monitor, resolved_at__isnull=True)


@email_alerts
class StopMonitoringTests(TestCase):
    def setUp(self):
        self.monitor = create_monitor(current_state=Monitor.State.UP, failure_threshold=2)

    def test_closes_open_incident_without_recovery_alert(self):
        incident = make_down(self.monitor)
        Monitor.objects.filter(pk=self.monitor.pk).update(enabled=False)

        closed_id = stop_monitoring(self.monitor.pk)

        incident.refresh_from_db()
        self.assertEqual(closed_id, incident.pk)
        self.assertIsNotNone(incident.resolved_at)
        self.assertTrue(incident.monitoring_stopped)
        self.assertFalse(alerts(RECOVERED).exists())

    def test_cancels_a_down_alert_not_sent_yet(self):
        make_down(self.monitor)
        delivery = Delivery.objects.get(notification__type=DOWN)
        stop_monitoring(self.monitor.pk)

        delivery.refresh_from_db()
        self.assertEqual(delivery.status, Delivery.Status.CANCELLED)
        self.assertEqual(send_queued_alerts().processed, 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_resets_state_and_every_location(self):
        make_down(self.monitor)
        stop_monitoring(self.monitor.pk)

        self.monitor.refresh_from_db()
        self.assertEqual(self.monitor.current_state, Monitor.State.UNKNOWN)
        self.assertEqual((self.monitor.consecutive_failures, self.monitor.consecutive_successes), (0, 0))
        self.assertIsNone(self.monitor.failure_streak_started_at)
        for status in LocationStatus.objects.filter(monitor=self.monitor):
            self.assertEqual(status.state, Monitor.State.UNKNOWN)
            self.assertEqual(status.consecutive_failures, 0)
            self.assertIsNone(status.failure_streak_started_at)

    def test_no_open_incident_is_fine(self):
        self.assertIsNone(stop_monitoring(self.monitor.pk))
        self.assertFalse(Incident.objects.exists())

    def test_check_finishing_after_disable_changes_nothing(self):
        incident = make_down(self.monitor)
        Monitor.objects.filter(pk=self.monitor.pk).update(enabled=False)
        stop_monitoring(self.monitor.pk)

        update = record_check_outcome(self.monitor.pk, uuid.uuid4(), failed())

        self.assertFalse(update.applied)
        self.monitor.refresh_from_db()
        self.assertEqual(self.monitor.current_state, Monitor.State.UNKNOWN)
        self.assertEqual(self.monitor.consecutive_failures, 0)
        self.assertEqual(Incident.objects.filter(monitor=self.monitor).count(), 1)
        incident.refresh_from_db()
        self.assertTrue(incident.monitoring_stopped)

    def test_reenabled_while_still_down_opens_a_new_incident_and_alerts(self):
        old = make_down(self.monitor)
        Monitor.objects.filter(pk=self.monitor.pk).update(enabled=False)
        stop_monitoring(self.monitor.pk)
        Monitor.objects.filter(pk=self.monitor.pk).update(enabled=True)

        record_check_outcome(self.monitor.pk, uuid.uuid4(), failed())
        self.monitor.refresh_from_db()
        self.assertEqual(self.monitor.current_state, Monitor.State.UNKNOWN)  # one failure is not enough
        record_check_outcome(self.monitor.pk, uuid.uuid4(), failed())

        self.monitor.refresh_from_db()
        self.assertEqual(self.monitor.current_state, Monitor.State.DOWN)
        new = Incident.objects.get(monitor=self.monitor, resolved_at__isnull=True)
        self.assertNotEqual(new.pk, old.pk)
        old.refresh_from_db()
        self.assertTrue(old.monitoring_stopped)
        self.assertGreater(new.started_at, old.resolved_at)
        self.assertTrue(alerts(DOWN).filter(data__incident_id=new.pk).exists())

    def test_reenabled_and_healthy_just_becomes_up(self):
        make_down(self.monitor)
        stop_monitoring(self.monitor.pk)
        record_check_outcome(self.monitor.pk, uuid.uuid4(), healthy())
        self.monitor.refresh_from_db()
        self.assertEqual(self.monitor.current_state, Monitor.State.UP)
        self.assertFalse(alerts(RECOVERED).exists())


class DisablingFromTheDashboardTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user("owner", password="unused-test-password")
        force_otp_login(self.client, user)
        self.monitor = create_monitor(current_state=Monitor.State.UP, failure_threshold=2)
        self.incident = make_down(self.monitor)

    def test_toggle_closes_the_incident(self):
        response = self.client.post(reverse("monitoring:monitor_toggle", args=[self.monitor.pk]), follow=True)
        self.incident.refresh_from_db()
        self.assertTrue(self.incident.monitoring_stopped)
        self.assertContains(response, "monitoring stopped")

    def test_toggle_back_on_does_not_touch_closed_incidents(self):
        url = reverse("monitoring:monitor_toggle", args=[self.monitor.pk])
        self.client.post(url)
        self.client.post(url)
        self.monitor.refresh_from_db()
        self.assertTrue(self.monitor.enabled)
        self.assertEqual(self.monitor.current_state, Monitor.State.UNKNOWN)
        self.assertEqual(Incident.objects.filter(monitor=self.monitor).count(), 1)

    def test_unticking_enabled_in_the_edit_form_closes_the_incident(self):
        form = MonitorForm(
            instance=self.monitor,
            data={
                "name": self.monitor.name,
                "url": self.monitor.url,
                "enabled": "",
                "interval_seconds": 300,
                "timeout_seconds": 10,
                "failure_threshold": 2,
                "recovery_threshold": 1,
                "expected_status_min": 200,
                "expected_status_max": 399,
                "follow_redirects": "on",
            },
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.incident.refresh_from_db()
        self.assertTrue(self.incident.monitoring_stopped)

    def test_stopped_incident_is_labelled_in_history(self):
        self.client.post(reverse("monitoring:monitor_toggle", args=[self.monitor.pk]))
        response = self.client.get(reverse("monitoring:incident_history"))
        self.assertContains(response, "STOPPED")


class _AppsBefore0009:
    """The live models, plus a stand-in for NotificationEvent, which 0009 removed after
    alerts moved to kvn-notify. The 0007 step only cancelled unsent events with it."""

    def get_model(self, app_label, model_name):
        if model_name == "NotificationEvent":
            return MagicMock()
        return apps.get_model(app_label, model_name)


class MigrationTests(TestCase):
    """The 0007 data step closes incidents of monitors that were already disabled."""

    def test_existing_disabled_monitors_get_their_incident_closed(self):
        down = create_monitor(name="Old test", current_state=Monitor.State.UP, failure_threshold=2)
        incident = make_down(down)
        last_check = CheckResult.objects.filter(monitor=down).order_by("-checked_at").first().checked_at
        Monitor.objects.filter(pk=down.pk).update(enabled=False)  # disabled the old way: incident left open
        active = create_monitor(name="Still on", current_state=Monitor.State.UP, failure_threshold=2)
        active_incident = make_down(active)

        migration = importlib.import_module("monitoring.migrations.0007_incident_monitoring_stopped")
        migration.close_incidents_of_disabled_monitors(_AppsBefore0009(), None)

        incident.refresh_from_db()
        active_incident.refresh_from_db()
        down.refresh_from_db()
        self.assertTrue(incident.monitoring_stopped)
        self.assertIsNotNone(incident.resolved_at)
        self.assertEqual(incident.resolved_at, last_check)
        self.assertEqual(down.current_state, Monitor.State.UNKNOWN)
        self.assertIsNone(active_incident.resolved_at)
        self.assertFalse(active_incident.monitoring_stopped)
