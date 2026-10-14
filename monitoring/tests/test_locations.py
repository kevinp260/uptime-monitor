import uuid
from datetime import timedelta

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from monitoring.models import Agent, CheckResult, Incident, LocationStatus, Monitor, NotificationEvent
from monitoring.services import stats
from monitoring.services.checker import CheckOutcome
from monitoring.services.state_machine import majority, record_check_outcome
from monitoring.tests.factories import create_monitor


def ok(ms=100):
    return CheckOutcome(True, 200, ms, final_url="https://example.com/")


def bad(message="HTTP 502 Bad Gateway"):
    return CheckOutcome(False, 502, 80, "HTTP_ERROR", message, "https://example.com/")


def make_agent(name):
    agent = Agent(name=name)
    agent.set_new_token()
    agent.save()
    return agent


@override_settings(PRIMARY_LOCATION_NAME="Monitor server", WEB_PUSH_ENABLED=False)
class MajorityTests(TestCase):
    def setUp(self):
        self.monitor = create_monitor(current_state="UP", failure_threshold=2, recovery_threshold=1)
        self.frankfurt = make_agent("Frankfurt")
        self.now = timezone.now()
        self.tick = 0

    def report(self, outcome, agent=None):
        self.tick += 1
        return record_check_outcome(
            self.monitor.pk, uuid.uuid4(), outcome, agent=agent, checked_at=self.now + timedelta(seconds=self.tick)
        )

    def state(self):
        self.monitor.refresh_from_db()
        return self.monitor.current_state

    def test_majority_sizes(self):
        self.assertEqual([majority(n) for n in (1, 2, 3, 4, 5)], [1, 2, 2, 3, 3])

    def test_one_location_failing_is_not_an_outage(self):
        self.report(ok(), self.frankfurt)
        self.report(bad())
        self.report(bad())
        self.assertEqual(self.state(), "UP")
        self.assertFalse(Incident.objects.exists())
        primary = LocationStatus.objects.get(monitor=self.monitor, agent__isnull=True)
        self.assertEqual(primary.state, "DOWN")  # the built-in checker alone sees it down

    def test_outage_needs_both_of_two_locations(self):
        self.report(ok(), self.frankfurt)
        self.report(bad())
        self.report(bad())
        self.report(bad(), self.frankfurt)
        update = self.report(bad("Connection failed"), self.frankfurt)
        self.assertEqual((update.previous_state, update.current_state), ("UP", "DOWN"))
        incident = Incident.objects.get()
        self.assertEqual(incident.started_at, self.now + timedelta(seconds=2))  # the earliest failing location
        self.assertEqual(incident.detected_from, "Frankfurt, Monitor server")
        self.assertEqual(NotificationEvent.objects.filter(event_type="DOWN").count(), 1)

    def test_recovers_when_majority_no_longer_down(self):
        self.report(bad())
        self.report(bad(), self.frankfurt)
        self.report(bad())
        self.report(bad(), self.frankfurt)
        self.assertEqual(self.state(), "DOWN")
        update = self.report(ok(), self.frankfurt)
        self.assertEqual(update.current_state, "UP")
        self.assertIsNotNone(Incident.objects.get().resolved_at)
        self.assertEqual(NotificationEvent.objects.filter(event_type="RECOVERY").count(), 1)

    def test_three_locations_need_two(self):
        tirana = make_agent("Tirana")
        for agent in (None, self.frankfurt, tirana):
            self.report(ok(), agent)
        for _ in range(2):
            self.report(bad(), tirana)
        self.assertEqual(self.state(), "UP")
        for _ in range(2):
            self.report(bad())
        self.assertEqual(self.state(), "DOWN")
        self.assertEqual(Incident.objects.get().detected_from, "Monitor server, Tirana")

    def test_stale_and_disabled_locations_do_not_vote(self):
        stale = make_agent("Stale")
        LocationStatus.objects.create(
            monitor=self.monitor, agent=stale, state="UP", last_checked_at=self.now - timedelta(hours=3)
        )
        disabled = make_agent("Disabled")
        disabled.enabled = False
        disabled.save()
        LocationStatus.objects.create(monitor=self.monitor, agent=disabled, state="UP", last_checked_at=self.now)
        self.report(bad())
        self.report(bad())
        self.assertEqual(self.state(), "DOWN")  # only the built-in checker voted

    def test_agent_checks_do_not_touch_primary_fields(self):
        self.report(ok(50))
        self.report(bad(), self.frankfurt)
        self.monitor.refresh_from_db()
        self.assertEqual(self.monitor.last_response_time_ms, 50)
        self.assertEqual(self.monitor.last_error, "")
        self.assertEqual(self.monitor.consecutive_failures, 0)
        agent_status = LocationStatus.objects.get(agent=self.frankfurt)
        self.assertEqual(agent_status.consecutive_failures, 1)
        self.assertEqual(CheckResult.objects.filter(agent=self.frankfurt).count(), 1)

    def test_out_of_order_agent_result_is_stored_but_not_applied(self):
        record_check_outcome(self.monitor.pk, uuid.uuid4(), bad(), agent=self.frankfurt, checked_at=self.now)
        late = record_check_outcome(
            self.monitor.pk, uuid.uuid4(), ok(), agent=self.frankfurt, checked_at=self.now - timedelta(minutes=5)
        )
        self.assertFalse(late.applied)
        status = LocationStatus.objects.get(agent=self.frankfurt)
        self.assertEqual((status.consecutive_failures, status.last_success), (1, False))
        self.assertEqual(CheckResult.objects.filter(agent=self.frankfurt).count(), 2)

    def test_duplicate_agent_result_is_idempotent(self):
        check_id = uuid.uuid4()
        record_check_outcome(self.monitor.pk, check_id, bad(), agent=self.frankfurt)
        again = record_check_outcome(self.monitor.pk, check_id, bad(), agent=self.frankfurt)
        self.assertTrue(again.duplicate)
        self.assertEqual(LocationStatus.objects.get(agent=self.frankfurt).consecutive_failures, 1)

    def test_existing_outage_survives_upgrade(self):
        # A monitor that was DOWN before agents existed has no LocationStatus yet.
        monitor = create_monitor(name="Old", current_state=Monitor.State.DOWN, consecutive_failures=3)
        Incident.objects.create(monitor=monitor, started_at=self.now, detected_at=self.now)
        record_check_outcome(monitor.pk, uuid.uuid4(), bad())
        monitor.refresh_from_db()
        self.assertEqual(monitor.current_state, "DOWN")
        self.assertEqual(monitor.consecutive_failures, 4)
        self.assertEqual(Incident.objects.get(monitor=monitor).failure_count, 1)


class LocationStatsTests(TestCase):
    def test_charts_and_uptime_ignore_agent_checks(self):
        monitor = create_monitor(current_state="UP")
        agent = make_agent("Frankfurt")
        now = timezone.now()
        CheckResult.objects.create(monitor=monitor, checked_at=now, success=True, response_time_ms=100)
        CheckResult.objects.create(monitor=monitor, agent=agent, checked_at=now, success=False, response_time_ms=900)
        bucket = stats.hourly_buckets([monitor.pk], now=now)[monitor.pk][-1]
        self.assertEqual((bucket.total, bucket.successes, bucket.avg_ms), (1, 1, 100))
        periods = {p["key"]: p for p in stats.uptime_periods(monitor, now=now)}
        self.assertEqual(periods["24h"]["uptime"], 100.0)
        self.assertEqual(stats.latency_series(monitor, "24h", now=now).checks, 1)

    def test_location_rows(self):
        monitor = create_monitor(current_state="UP")
        agent = make_agent("Frankfurt")
        record_check_outcome(monitor.pk, uuid.uuid4(), ok())
        record_check_outcome(monitor.pk, uuid.uuid4(), bad(), agent=agent)
        rows = stats.location_rows(monitor)
        self.assertEqual([r.is_primary for r in rows], [True, False])
        self.assertEqual(rows[1].name, "Frankfurt")
        self.assertEqual((rows[1].checks_24h, rows[1].uptime_24h), (1, 0.0))
        self.assertTrue(rows[1].voting)


class UpgradeMigrationTests(TransactionTestCase):
    """Upgrading must carry an outage that is in progress over to the new location state."""

    before = [("monitoring", "0004_content_checks")]
    after = [("monitoring", "0005_remote_agents")]

    def test_existing_monitor_state_is_copied(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.before)
        old_apps = executor.loader.project_state(self.before).apps
        OldMonitor = old_apps.get_model("monitoring", "Monitor")
        streak = timezone.now() - timedelta(minutes=20)
        OldMonitor.objects.create(
            name="Mid-outage",
            url="https://example.com/",
            current_state="DOWN",
            consecutive_failures=5,
            failure_streak_started_at=streak,
            last_checked_at=timezone.now(),
            last_error="HTTP 502 Bad Gateway",
        )
        OldMonitor.objects.create(name="Never checked", url="https://example.org/")

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(self.after)
        new_apps = executor.loader.project_state(self.after).apps
        statuses = {s.monitor.name: s for s in new_apps.get_model("monitoring", "LocationStatus").objects.all()}
        down = statuses["Mid-outage"]
        self.assertIsNone(down.agent_id)
        self.assertEqual((down.state, down.consecutive_failures, down.last_success), ("DOWN", 5, False))
        self.assertEqual(down.failure_streak_started_at, streak)
        fresh = statuses["Never checked"]
        self.assertEqual((fresh.state, fresh.last_success), ("UNKNOWN", None))

        # Leave the database fully migrated for the tests that follow.
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())


@override_settings(PRIMARY_LOCATION_NAME="Monitor server", WEB_PUSH_ENABLED=False)
class ReviewFindingTests(TestCase):
    """Regression tests for issues found in code review of the multi-location logic."""

    def setUp(self):
        self.monitor = create_monitor(current_state="UP", failure_threshold=2, recovery_threshold=1, interval_seconds=300)
        self.frankfurt = make_agent("Frankfurt")
        self.home = make_agent("Home")

    def test_replayed_old_results_do_not_vote(self):
        now = timezone.now()
        # Current picture: the built-in checker sees DOWN, Frankfurt sees UP.
        record_check_outcome(self.monitor.pk, uuid.uuid4(), ok(), agent=self.frankfurt, checked_at=now)
        record_check_outcome(self.monitor.pk, uuid.uuid4(), bad(), checked_at=now)
        record_check_outcome(self.monitor.pk, uuid.uuid4(), bad(), checked_at=now)
        # "Home" was offline and now uploads failures it buffered 40 minutes ago.
        for minutes in (41, 40):
            update = record_check_outcome(
                self.monitor.pk, uuid.uuid4(), bad(), agent=self.home, checked_at=now - timedelta(minutes=minutes)
            )
            self.assertFalse(update.applied)
        self.monitor.refresh_from_db()
        self.assertEqual(self.monitor.current_state, "UP")  # 1 of 2 current locations, not a majority
        self.assertFalse(Incident.objects.exists())
        home = LocationStatus.objects.get(agent=self.home)
        self.assertEqual(home.state, "DOWN")  # its history is still recorded
        self.assertEqual(CheckResult.objects.filter(agent=self.home).count(), 2)

    @override_settings(
        EMAIL_ENABLED=True,
        ALERT_EMAIL_TO=["owner@example.com"],
        DEFAULT_FROM_EMAIL="monitor@example.com",
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    def test_recovery_email_reports_the_check_that_recovered(self):
        from django.core import mail

        from monitoring.tasks import send_notification_event

        now = timezone.now()
        for i in range(2):
            record_check_outcome(self.monitor.pk, uuid.uuid4(), bad(), checked_at=now + timedelta(seconds=i))
            record_check_outcome(
                self.monitor.pk, uuid.uuid4(), bad(), agent=self.frankfurt, checked_at=now + timedelta(seconds=i)
            )
        self.assertEqual(Monitor.objects.get(pk=self.monitor.pk).current_state, "DOWN")
        # Frankfurt recovers first; the built-in checker's latest result is still a 502.
        record_check_outcome(self.monitor.pk, uuid.uuid4(), ok(140), agent=self.frankfurt, checked_at=now + timedelta(seconds=5))
        incident = Incident.objects.get()
        self.assertEqual((incident.recovered_from, incident.recovery_status_code, incident.recovery_response_time_ms), ("Frankfurt", 200, 140))
        send_notification_event.run(NotificationEvent.objects.get(event_type="RECOVERY").pk)
        body = mail.outbox[0].body
        self.assertIn("HTTP status: 200", body)
        self.assertIn("Response time: 140 ms", body)
        self.assertIn("Seen from: Frankfurt", body)
        self.assertNotIn("502", body)

    def test_down_email_uses_the_confirming_check(self):
        now = timezone.now()
        record_check_outcome(self.monitor.pk, uuid.uuid4(), CheckOutcome(False, None, 10000, "TIMEOUT", "Request exceeded 10 seconds"), checked_at=now)
        record_check_outcome(self.monitor.pk, uuid.uuid4(), CheckOutcome(False, None, 10000, "TIMEOUT", "Request exceeded 10 seconds"), checked_at=now)
        self.assertEqual(Incident.objects.get().last_response_time_ms, 10000)

    def test_duplicate_racing_the_original_is_reported_as_duplicate(self):
        from unittest.mock import patch

        from monitoring.services import state_machine

        check_id = uuid.uuid4()
        real_duplicate = state_machine._duplicate
        calls = []

        def racing_duplicate(execution_id):
            calls.append(execution_id)
            if len(calls) == 1:
                # The original request commits between our first check and the lock.
                CheckResult.objects.create(execution_id=execution_id, monitor=self.monitor, agent=self.frankfurt, success=False)
                return None
            return real_duplicate(execution_id)

        with patch.object(state_machine, "_duplicate", side_effect=racing_duplicate):
            update = record_check_outcome(self.monitor.pk, check_id, bad(), agent=self.frankfurt)
        self.assertTrue(update.duplicate)
        self.assertEqual(CheckResult.objects.filter(execution_id=check_id).count(), 1)
