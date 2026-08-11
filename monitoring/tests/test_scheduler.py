from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from monitoring.services.scheduler import claim_due_monitors, claim_monitor_execution
from monitoring.tests.factories import create_monitor


class SchedulerTests(TestCase):
    def test_claim_moves_next_time_from_schedule_and_prevents_reclaim(self):
        now = timezone.now()
        monitor = create_monitor(next_check_at=now - timedelta(seconds=10), interval_seconds=300)
        first = claim_due_monitors(now=now)
        second = claim_due_monitors(now=now)
        monitor.refresh_from_db()
        self.assertEqual([claim.monitor_id for claim in first], [monitor.pk])
        self.assertEqual(second, [])
        self.assertEqual(monitor.next_check_at, now - timedelta(seconds=10) + timedelta(seconds=300))

    def test_stale_schedule_skips_missed_intervals_without_permanent_drift(self):
        now = timezone.now()
        monitor = create_monitor(next_check_at=now - timedelta(minutes=16), interval_seconds=300)
        claim_due_monitors(now=now)
        monitor.refresh_from_db()
        self.assertGreater(monitor.next_check_at, now)
        self.assertLessEqual(monitor.next_check_at, now + timedelta(minutes=5))

    def test_disabled_monitor_is_not_claimed(self):
        create_monitor(enabled=False, next_check_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(claim_due_monitors(), [])

    def test_persisted_execution_lock_prevents_concurrent_check_claims(self):
        monitor = create_monitor()
        self.assertIsNotNone(claim_monitor_execution(monitor.pk))
        self.assertIsNone(claim_monitor_execution(monitor.pk))
