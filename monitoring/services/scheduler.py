import uuid
from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from monitoring.models import CheckResult, Monitor


@dataclass(frozen=True)
class MonitorClaim:
    monitor_id: int
    execution_id: uuid.UUID
    scheduled_for: object


def _next_schedule(scheduled_for, interval_seconds, now):
    next_check = scheduled_for + timedelta(seconds=interval_seconds)
    if next_check <= now:
        missed_intervals = int((now - next_check).total_seconds() // interval_seconds) + 1
        next_check += timedelta(seconds=missed_intervals * interval_seconds)
    return next_check


@transaction.atomic
def claim_due_monitors(*, now=None, limit=100):
    now = now or timezone.now()
    due = (
        Monitor.objects.select_for_update(skip_locked=True)
        .filter(enabled=True)
        .filter(Q(next_check_at__isnull=True) | Q(next_check_at__lte=now))
        .order_by("next_check_at", "pk")[:limit]
    )
    claims = []
    for monitor in due:
        scheduled_for = monitor.next_check_at or now
        monitor.next_check_at = _next_schedule(scheduled_for, monitor.interval_seconds, now)
        monitor.save(update_fields=["next_check_at", "updated_at"])
        claims.append(MonitorClaim(monitor.pk, uuid.uuid4(), scheduled_for))
    return claims


def claim_monitor_execution(monitor_id, *, now=None):
    now = now or timezone.now()
    monitor = Monitor.objects.filter(pk=monitor_id, enabled=True).only("timeout_seconds").first()
    if not monitor:
        return None
    # A check normally ends within its timeout; a server that stalls mid-read can add
    # at most one more timeout before the deadline is noticed. Lease for both, plus margin.
    lock_until = now + timedelta(seconds=2 * monitor.timeout_seconds + 30)
    lock_token = uuid.uuid4()
    claimed = (
        Monitor.objects.filter(pk=monitor_id, enabled=True)
        .filter(Q(check_lock_until__isnull=True) | Q(check_lock_until__lt=now))
        .update(check_lock_until=lock_until, check_lock_token=lock_token)
    )
    if not claimed:
        return None
    claimed_monitor = Monitor.objects.get(pk=monitor_id)
    claimed_monitor.execution_lock_token = lock_token
    return claimed_monitor


def release_monitor_execution(monitor_id, lock_token):
    Monitor.objects.filter(pk=monitor_id, check_lock_token=lock_token).update(
        check_lock_until=None, check_lock_token=None
    )


def execution_already_recorded(execution_id):
    return CheckResult.objects.filter(execution_id=execution_id).exists()
