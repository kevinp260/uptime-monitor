from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from monitoring.models import CheckResult, Incident, Monitor, NotificationEvent


@dataclass(frozen=True)
class StateUpdate:
    check_result_id: int
    previous_state: str
    current_state: str
    incident_id: int | None = None
    notification_event_id: int | None = None
    duplicate: bool = False


def _notification_provider():
    return "webpush" if settings.WEB_PUSH_ENABLED else "email"


def _incident_from_failure(monitor, outcome, checked_at):
    first_failure = (
        CheckResult.objects.filter(
            monitor=monitor,
            success=False,
            checked_at__gte=monitor.failure_streak_started_at or checked_at,
        )
        .order_by("checked_at", "pk")
        .first()
    )
    return Incident.objects.create(
        monitor=monitor,
        started_at=monitor.failure_streak_started_at or checked_at,
        detected_at=checked_at,
        initial_error_type=(first_failure.error_type if first_failure else outcome.error_type),
        initial_error_message=(first_failure.error_message if first_failure else outcome.error_message),
        initial_status_code=(first_failure.status_code if first_failure else outcome.status_code),
        last_error_type=outcome.error_type,
        last_error_message=outcome.error_message,
        last_status_code=outcome.status_code,
        failure_count=monitor.consecutive_failures,
    )


@transaction.atomic
def record_check_outcome(monitor_id, execution_id, outcome, *, checked_at=None):
    checked_at = checked_at or timezone.now()
    existing = CheckResult.objects.filter(execution_id=execution_id).first()
    if existing:
        return StateUpdate(
            check_result_id=existing.pk,
            previous_state=existing.monitor.current_state,
            current_state=existing.monitor.current_state,
            duplicate=True,
        )

    monitor = Monitor.objects.select_for_update().get(pk=monitor_id)
    previous_state = monitor.current_state
    check_result = CheckResult.objects.create(
        execution_id=execution_id,
        monitor=monitor,
        checked_at=checked_at,
        success=outcome.success,
        status_code=outcome.status_code,
        response_time_ms=outcome.response_time_ms,
        error_type=outcome.error_type,
        error_message=outcome.error_message,
        final_url=outcome.final_url,
    )

    monitor.last_checked_at = checked_at
    monitor.last_status_code = outcome.status_code
    monitor.last_response_time_ms = outcome.response_time_ms
    monitor.last_error = outcome.error_message if not outcome.success else ""
    incident = None
    event = None

    if outcome.success:
        monitor.consecutive_successes += 1
        monitor.consecutive_failures = 0
        if previous_state == Monitor.State.DOWN:
            incident = Incident.objects.select_for_update().filter(monitor=monitor, resolved_at__isnull=True).first()
            if incident:
                incident.recovery_count = monitor.consecutive_successes
                if monitor.consecutive_successes >= monitor.recovery_threshold:
                    monitor.current_state = Monitor.State.UP
                    monitor.failure_streak_started_at = None
                    incident.resolved_at = checked_at
                    incident.save(update_fields=["recovery_count", "resolved_at"])
                    event, _ = NotificationEvent.objects.get_or_create(
                        incident=incident,
                        event_type=NotificationEvent.EventType.RECOVERY,
                        provider=_notification_provider(),
                    )
                else:
                    incident.save(update_fields=["recovery_count"])
            elif monitor.consecutive_successes >= monitor.recovery_threshold:
                monitor.current_state = Monitor.State.UP
                monitor.failure_streak_started_at = None
        else:
            monitor.current_state = Monitor.State.UP
            monitor.failure_streak_started_at = None
            monitor.consecutive_successes = min(monitor.consecutive_successes, monitor.recovery_threshold)
    else:
        monitor.consecutive_successes = 0
        monitor.consecutive_failures += 1
        if previous_state != Monitor.State.DOWN and monitor.consecutive_failures == 1:
            monitor.failure_streak_started_at = checked_at

        if previous_state == Monitor.State.DOWN:
            incident = Incident.objects.select_for_update().filter(monitor=monitor, resolved_at__isnull=True).first()
            if incident:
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
        elif monitor.consecutive_failures >= monitor.failure_threshold:
            monitor.current_state = Monitor.State.DOWN
            incident = _incident_from_failure(monitor, outcome, checked_at)
            event, _ = NotificationEvent.objects.get_or_create(
                incident=incident,
                event_type=NotificationEvent.EventType.DOWN,
                provider=_notification_provider(),
            )

    monitor.save(
        update_fields=[
            "last_checked_at",
            "last_status_code",
            "last_response_time_ms",
            "last_error",
            "consecutive_failures",
            "consecutive_successes",
            "failure_streak_started_at",
            "current_state",
            "updated_at",
        ]
    )
    return StateUpdate(
        check_result_id=check_result.pk,
        previous_state=previous_state,
        current_state=monitor.current_state,
        incident_id=incident.pk if incident else None,
        notification_event_id=event.pk if event else None,
    )
