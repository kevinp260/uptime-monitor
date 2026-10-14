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


def _voting_locations(monitor, reporter, now):
    """Locations whose latest result is recent enough to count, always including the reporter."""
    statuses = [
        s
        for s in LocationStatus.objects.select_related("agent").filter(monitor=monitor)
        if (s.agent_id is None or s.agent.enabled)
    ]
    voters = [s for s in statuses if s.pk == reporter.pk or s.is_fresh(now, monitor)]
    if all(s.pk != reporter.pk for s in voters):
        voters.append(reporter)
    return voters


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


@transaction.atomic
def record_check_outcome(monitor_id, execution_id, outcome, *, checked_at=None, agent=None):
    """Store one check from one location and update monitor state, incidents and alerts."""
    checked_at = checked_at or timezone.now()
    existing = CheckResult.objects.filter(execution_id=execution_id).first()
    if existing:
        return StateUpdate(
            check_result_id=existing.pk,
            previous_state=existing.monitor.current_state,
            current_state=existing.monitor.current_state,
            duplicate=True,
        )

    # Locking the monitor row serialises every location's updates for this monitor.
    monitor = Monitor.objects.select_for_update().get(pk=monitor_id)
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

    reporter = _location_status(monitor, agent)
    if reporter.pk and reporter.last_checked_at and checked_at < reporter.last_checked_at:
        # A late, out-of-order result (e.g. from a batched agent) is kept as history
        # but must not rewind that location's state.
        return StateUpdate(check_result.pk, previous_state, previous_state, applied=False)

    _advance_location(reporter, outcome, checked_at, monitor)
    voters = _voting_locations(monitor, reporter, timezone.now())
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
                incident.save(update_fields=["recovery_count", "resolved_at"])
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
            incident.save(
                update_fields=[
                    "failure_count",
                    "recovery_count",
                    "last_error_type",
                    "last_error_message",
                    "last_status_code",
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
