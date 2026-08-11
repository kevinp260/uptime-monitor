import uuid
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from monitoring.models import CheckResult, Incident, Monitor, NotificationEvent
from monitoring.services.checker import CheckOutcome
from monitoring.services.state_machine import record_check_outcome
from monitoring.tests.factories import create_monitor


def healthy(status=200):
    return CheckOutcome(True, status, 120, final_url="https://example.com/")


def failed(status=502, error_type=CheckResult.ErrorType.HTTP_ERROR, message=None):
    return CheckOutcome(
        False,
        status,
        180,
        error_type,
        message or f"HTTP {status} Bad Gateway",
        "https://example.com/",
    )


class StateMachineTests(TestCase):
    def test_unknown_success_becomes_up_without_alert(self):
        monitor = create_monitor(current_state=Monitor.State.UNKNOWN)
        update = record_check_outcome(monitor.pk, uuid.uuid4(), healthy())
        monitor.refresh_from_db()
        self.assertEqual(update.current_state, Monitor.State.UP)
        self.assertEqual(monitor.current_state, Monitor.State.UP)
        self.assertEqual(monitor.consecutive_successes, 1)
        self.assertFalse(NotificationEvent.objects.exists())

    def test_single_temporary_failure_keeps_up_and_does_not_alert(self):
        monitor = create_monitor(current_state=Monitor.State.UP, failure_threshold=2)
        record_check_outcome(monitor.pk, uuid.uuid4(), failed())
        monitor.refresh_from_db()
        self.assertEqual(monitor.current_state, Monitor.State.UP)
        self.assertEqual(monitor.consecutive_failures, 1)
        self.assertFalse(Incident.objects.exists())
        self.assertFalse(NotificationEvent.objects.exists())

    def test_confirmed_outage_starts_at_first_failure_and_creates_one_event(self):
        monitor = create_monitor(current_state=Monitor.State.UP, failure_threshold=2)
        first_at = timezone.now() - timedelta(minutes=5)
        detected_at = timezone.now()
        record_check_outcome(monitor.pk, uuid.uuid4(), failed(502, message="first 502"), checked_at=first_at)
        update = record_check_outcome(monitor.pk, uuid.uuid4(), failed(503, message="second 503"), checked_at=detected_at)
        monitor.refresh_from_db()
        incident = Incident.objects.get()
        self.assertEqual(update.current_state, Monitor.State.DOWN)
        self.assertEqual(incident.started_at, first_at)
        self.assertEqual(incident.detected_at, detected_at)
        self.assertEqual(incident.initial_error_message, "first 502")
        self.assertEqual(incident.last_error_message, "second 503")
        self.assertEqual(incident.failure_count, 2)
        self.assertEqual(NotificationEvent.objects.get().event_type, NotificationEvent.EventType.DOWN)

    def test_continued_outage_does_not_duplicate_incident_or_alert(self):
        monitor = create_monitor(current_state=Monitor.State.UP, failure_threshold=1)
        record_check_outcome(monitor.pk, uuid.uuid4(), failed())
        for _ in range(3):
            record_check_outcome(monitor.pk, uuid.uuid4(), failed(504))
        self.assertEqual(Incident.objects.count(), 1)
        self.assertEqual(NotificationEvent.objects.count(), 1)
        self.assertEqual(Incident.objects.get().failure_count, 4)

    def test_recovery_resolves_incident_and_creates_one_recovery_event(self):
        monitor = create_monitor(current_state=Monitor.State.UP, failure_threshold=1, recovery_threshold=1)
        record_check_outcome(monitor.pk, uuid.uuid4(), failed())
        update = record_check_outcome(monitor.pk, uuid.uuid4(), healthy())
        monitor.refresh_from_db()
        incident = Incident.objects.get()
        self.assertEqual(update.current_state, Monitor.State.UP)
        self.assertIsNotNone(incident.resolved_at)
        self.assertEqual(incident.recovery_count, 1)
        self.assertEqual(
            set(NotificationEvent.objects.values_list("event_type", flat=True)),
            {NotificationEvent.EventType.DOWN, NotificationEvent.EventType.RECOVERY},
        )
        record_check_outcome(monitor.pk, uuid.uuid4(), healthy())
        self.assertEqual(NotificationEvent.objects.count(), 2)

    def test_recovery_threshold_requires_consecutive_successes(self):
        monitor = create_monitor(current_state=Monitor.State.UP, failure_threshold=1, recovery_threshold=2)
        record_check_outcome(monitor.pk, uuid.uuid4(), failed())
        record_check_outcome(monitor.pk, uuid.uuid4(), healthy())
        monitor.refresh_from_db()
        self.assertEqual(monitor.current_state, Monitor.State.DOWN)
        self.assertIsNone(Incident.objects.get().resolved_at)
        record_check_outcome(monitor.pk, uuid.uuid4(), healthy())
        monitor.refresh_from_db()
        self.assertEqual(monitor.current_state, Monitor.State.UP)

    def test_execution_id_is_idempotent(self):
        monitor = create_monitor(current_state=Monitor.State.UP, failure_threshold=2)
        execution_id = uuid.uuid4()
        first = record_check_outcome(monitor.pk, execution_id, failed())
        duplicate = record_check_outcome(monitor.pk, execution_id, failed())
        monitor.refresh_from_db()
        self.assertFalse(first.duplicate)
        self.assertTrue(duplicate.duplicate)
        self.assertEqual(monitor.consecutive_failures, 1)
        self.assertEqual(CheckResult.objects.count(), 1)
