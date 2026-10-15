"""UP/DOWN state, incidents and outage notifications.

Each location (the built-in checker and every agent) keeps its own failure/recovery
counters in ``LocationStatus`` and applies the monitor's thresholds to its own checks.
The monitor is DOWN when a majority of the locations that reported recently are DOWN.

With only the built-in checker there is a single location, the majority is 1 of 1,
and behaviour is exactly the classic single-checker state machine. The Monitor's
counter and ``last_*`` fields always mirror the built-in checker for display.
"""

from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from monitoring.models import CheckResult, Incident, LocationStatus, Monitor, NotificationEvent


@dataclass(frozen=True)
class StateUpdate:
    check_result_id: int
    previous_state: str
    current_state: str
    incident_id: int | None = None
    notification_event_id: int | None = None
    duplicate: bool = False
    applied: bool = True


def notification_provider():
    return "webpush" if settings.WEB_PUSH_ENABLED else "email"


def majority(location_count):
    return location_count // 2 + 1


def _location_status(monitor, agent):
    status = (
        LocationStatus.objects.select_for_update()
        .filter(monitor=monitor, agent=agent)
        .first()
        if agent is not None
        else LocationStatus.objects.select_for_update().filter(monitor=monitor, agent__isnull=True).first()
    )
    if status is not None:
        return status
    if agent is None:
        # First check after upgrading (or for a new monitor): start from the Monitor's
        # own counters so an in-progress streak or outage carries over seamlessly.
        return LocationStatus(
            monitor=monitor,
            state=monitor.current_state,
            consecutive_failures=monitor.consecutive_failures,
            consecutive_successes=monitor.consecutive_successes,
            failure_streak_started_at=monitor.failure_streak_started_at,
            last_checked_at=monitor.last_checked_at,
        )
    return LocationStatus(monitor=monitor, agent=agent)


def _advance_location(status, outcome, checked_at, monitor):
    """Apply one check to a location's counters using the monitor's thresholds."""
    if outcome.success:
        status.consecutive_successes += 1
        status.consecutive_failures = 0
        if status.state == Monitor.State.DOWN:
            if status.consecutive_successes >= monitor.recovery_threshold:
                status.state = Monitor.State.UP
                status.failure_streak_started_at = None
        else:
            status.state = Monitor.State.UP
            status.failure_streak_started_at = None
            status.consecutive_successes = min(status.consecutive_successes, monitor.recovery_threshold)
    else:
        status.consecutive_successes = 0
        status.consecutive_failures += 1
        if status.state != Monitor.State.DOWN:
            if status.consecutive_failures == 1:
                status.failure_streak_started_at = checked_at
            if status.consecutive_failures >= monitor.failure_threshold:
                status.state = Monitor.State.DOWN

    status.last_checked_at = checked_at
    status.last_success = outcome.success
    status.last_status_code = outcome.status_code
    status.last_response_time_ms = outcome.response_time_ms
    status.last_error = outcome.error_message if not outcome.success else ""
    tls = getattr(outcome, "tls_expires_at", None)
    if outcome.success:
        status.tls_expires_at = tls
    status.save()


def _voting_locations(monitor, now):
    """Enabled locations whose latest result is recent enough to describe the present."""
    return [
        s
        for s in LocationStatus.objects.select_related("agent").filter(monitor=monitor)
        if (s.agent_id is None or s.agent.enabled) and s.is_fresh(now, monitor)
    ]


def _incident_from_failure(monitor, outcome, checked_at, down_locations, reporter):
    started_at = min((s.failure_streak_started_at or checked_at) for s in down_locations)
    first_failure = (
        CheckResult.objects.filter(monitor=monitor, success=False, checked_at__gte=started_at)
        .order_by("checked_at", "pk")
        .first()
    )
    names = sorted(s.location_name for s in down_locations)
    return Incident.objects.create(
        monitor=monitor,
        started_at=started_at,
        detected_at=checked_at,
        initial_error_type=(first_failure.error_type if first_failure else outcome.error_type),
        initial_error_message=(first_failure.error_message if first_failure else outcome.error_message),
        initial_status_code=(first_failure.status_code if first_failure else outcome.status_code),
        last_error_type=outcome.error_type,
        last_error_message=outcome.error_message,
        last_status_code=outcome.status_code,
        last_response_time_ms=outcome.response_time_ms,
        failure_count=reporter.consecutive_failures,
        detected_from=", ".join(names)[:500],
    )


def _mirror_primary(monitor, status, outcome):
    monitor.last_checked_at = status.last_checked_at
    monitor.last_status_code = outcome.status_code
    monitor.last_response_time_ms = outcome.response_time_ms
    monitor.last_error = outcome.error_message if not outcome.success else ""
    monitor.consecutive_failures = status.consecutive_failures
    monitor.consecutive_successes = status.consecutive_successes
    monitor.failure_streak_started_at = status.failure_streak_started_at


def _duplicate(execution_id):
    existing = CheckResult.objects.select_related("monitor").filter(execution_id=execution_id).first()
    if existing is None:
        return None
    return StateUpdate(
        check_result_id=existing.pk,
        previous_state=existing.monitor.current_state,
        current_state=existing.monitor.current_state,
        duplicate=True,
    )


@transaction.atomic
def record_check_outcome(monitor_id, execution_id, outcome, *, checked_at=None, agent=None):
    """Store one check from one location and update monitor state, incidents and alerts."""
    checked_at = checked_at or timezone.now()
    duplicate = _duplicate(execution_id)
    if duplicate:
        return duplicate

    # Locking the monitor row serialises every location's updates for this monitor.
    monitor = Monitor.objects.select_for_update().get(pk=monitor_id)
    # Check again under the lock: a retried agent batch can race the original request.
    duplicate = _duplicate(execution_id)
    if duplicate:
        return duplicate
    previous_state = monitor.current_state
    check_result = CheckResult.objects.create(
        execution_id=execution_id,
        monitor=monitor,
        agent=agent,
        checked_at=checked_at,
        success=outcome.success,
        status_code=outcome.status_code,
        response_time_ms=outcome.response_time_ms,
        error_type=outcome.error_type,
        error_message=outcome.error_message,
        final_url=outcome.final_url,
    )

    if not monitor.enabled:
        # A check that was already running when the monitor was turned off: keep it
        # as history, but a stopped monitor has no state to change.
        return StateUpdate(check_result.pk, previous_state, previous_state, applied=False)

    reporter = _location_status(monitor, agent)
    if reporter.pk and reporter.last_checked_at and checked_at < reporter.last_checked_at:
        # A late, out-of-order result (e.g. from a batched agent) is kept as history
        # but must not rewind that location's state.
        return StateUpdate(check_result.pk, previous_state, previous_state, applied=False)

    _advance_location(reporter, outcome, checked_at, monitor)
    now = timezone.now()
    if agent is not None and not reporter.is_fresh(now, monitor):
        # A result replayed by an agent that was offline: it updates that location's
        # history and counters, but says nothing about the present, so it neither
        # votes nor changes the monitor's state. The agent's next live result will.
        return StateUpdate(check_result.pk, previous_state, previous_state, applied=False)
    voters = _voting_locations(monitor, now)
    down_locations = [s for s in voters if s.state == Monitor.State.DOWN]
    majority_down = len(down_locations) >= majority(len(voters))

    incident = None
    event = None
    if previous_state == Monitor.State.DOWN:
        incident = Incident.objects.select_for_update().filter(monitor=monitor, resolved_at__isnull=True).first()
        if not majority_down and any(s.state == Monitor.State.UP for s in voters):
            monitor.current_state = Monitor.State.UP
            if incident:
                incident.recovery_count = reporter.consecutive_successes
                incident.resolved_at = checked_at
                # Keep the observation that ended the outage: with several locations it
                # may come from an agent while the built-in checker still sees an error.
                incident.recovered_from = reporter.location_name[:100]
                incident.recovery_status_code = outcome.status_code if outcome.success else None
                incident.recovery_response_time_ms = outcome.response_time_ms if outcome.success else None
                incident.save(
                    update_fields=[
                        "recovery_count",
                        "resolved_at",
                        "recovered_from",
                        "recovery_status_code",
                        "recovery_response_time_ms",
                    ]
                )
                event, _ = NotificationEvent.objects.get_or_create(
                    incident=incident,
                    event_type=NotificationEvent.EventType.RECOVERY,
                    provider=notification_provider(),
                )
        elif incident and outcome.success:
            incident.recovery_count = reporter.consecutive_successes
            incident.save(update_fields=["recovery_count"])
        elif incident:
            incident.failure_count += 1
            incident.recovery_count = 0
            incident.last_error_type = outcome.error_type
            incident.last_error_message = outcome.error_message
            incident.last_status_code = outcome.status_code
            incident.last_response_time_ms = outcome.response_time_ms
            incident.save(
                update_fields=[
                    "failure_count",
                    "recovery_count",
                    "last_error_type",
                    "last_error_message",
                    "last_status_code",
                    "last_response_time_ms",
                ]
            )
    elif majority_down and not outcome.success:
        monitor.current_state = Monitor.State.DOWN
        incident = _incident_from_failure(monitor, outcome, checked_at, down_locations, reporter)
        event, _ = NotificationEvent.objects.get_or_create(
            incident=incident,
            event_type=NotificationEvent.EventType.DOWN,
            provider=notification_provider(),
        )
    elif outcome.success:
        monitor.current_state = Monitor.State.UP

    fields = ["current_state", "updated_at"]
    if reporter.is_primary:
        _mirror_primary(monitor, reporter, outcome)
        fields += [
            "last_checked_at",
            "last_status_code",
            "last_response_time_ms",
            "last_error",
            "consecutive_failures",
            "consecutive_successes",
            "failure_streak_started_at",
        ]
    monitor.save(update_fields=fields)
    return StateUpdate(
        check_result_id=check_result.pk,
        previous_state=previous_state,
        current_state=monitor.current_state,
        incident_id=incident.pk if incident else None,
        notification_event_id=event.pk if event else None,
    )


@transaction.atomic
def stop_monitoring(monitor_id, *, now=None):
    """Bring a monitor that was just turned off to a clean, neutral state.

    Its open incident is closed as "monitoring stopped" (no recovery alert, and an
    opening alert not sent yet is cancelled), and its state and counters return to
    UNKNOWN. If it is turned on again while still failing, the outage is confirmed
    afresh: a new incident and a new DOWN alert after the failure threshold.
    Returns the closed incident's id, or None.
    """
    now = now or timezone.now()
    monitor = Monitor.objects.select_for_update().filter(pk=monitor_id).first()
    if monitor is None:
        return None
    incident = Incident.objects.select_for_update().filter(monitor=monitor, resolved_at__isnull=True).first()
    if incident is not None:
        incident.resolved_at = max(now, incident.started_at)
        incident.monitoring_stopped = True
        incident.save(update_fields=["resolved_at", "monitoring_stopped"])
        NotificationEvent.objects.filter(
            incident=incident,
            event_type=NotificationEvent.EventType.DOWN,
            status__in=[NotificationEvent.Status.PENDING, NotificationEvent.Status.FAILED],
        ).update(status=NotificationEvent.Status.CANCELLED, claimed_until=None)
    LocationStatus.objects.filter(monitor=monitor).update(
        state=Monitor.State.UNKNOWN,
        consecutive_failures=0,
        consecutive_successes=0,
        failure_streak_started_at=None,
    )
    monitor.current_state = Monitor.State.UNKNOWN
    monitor.consecutive_failures = 0
    monitor.consecutive_successes = 0
    monitor.failure_streak_started_at = None
    monitor.save(
        update_fields=[
            "current_state",
            "consecutive_failures",
            "consecutive_successes",
            "failure_streak_started_at",
            "updated_at",
        ]
    )
    return incident.pk if incident else None
