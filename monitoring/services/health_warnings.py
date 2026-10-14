"""Warnings for monitors that are UP but need attention: expiring certificates and slowdowns.

Kept separate from ``state_machine`` on purpose: outages (UP/DOWN, incidents) and
warnings never influence each other, and a bug here can never mark a site DOWN.
Evaluation is state-based, so a skipped or crashed evaluation heals on the next check.
"""

import logging
import statistics
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from monitoring.models import CheckResult, Monitor, MonitorWarning, NotificationEvent

from .state_machine import notification_provider
from .stats import compute_latency_baseline, slow_threshold_for


logger = logging.getLogger(__name__)

BASELINE_REFRESH = timedelta(hours=1)
# A slow warning clears once the recent median drops below this share of the threshold,
# so a site hovering right at the line does not flap between alert and all-clear.
SLOW_CLEAR_RATIO = 0.8


def _queue(warning, event_type):
    event, _ = NotificationEvent.objects.get_or_create(
        warning=warning,
        event_type=event_type,
        provider=notification_provider(),
    )
    return event.pk


def _open_warning(monitor, kind):
    return (
        MonitorWarning.objects.select_for_update()
        .filter(monitor=monitor, kind=kind, resolved_at__isnull=True)
        .first()
    )


def refresh_baseline_if_stale(monitor, *, now):
    if monitor.latency_baseline_at and now - monitor.latency_baseline_at < BASELINE_REFRESH:
        return
    baseline = compute_latency_baseline(monitor.pk, now=now, since=monitor.baseline_reset_at)
    monitor.latency_baseline_ms = baseline.p50_ms
    monitor.latency_baseline_p95_ms = baseline.p95_ms
    monitor.latency_baseline_at = now
    monitor.save(update_fields=["latency_baseline_ms", "latency_baseline_p95_ms", "latency_baseline_at"])


def _days_left(expires_at, now):
    return max(0, int((expires_at - now).total_seconds() // 86400))


def _ssl_detail(host, expires_at, now):
    local = timezone.localtime(expires_at)
    days = _days_left(expires_at, now)
    when = "today" if days == 0 else f"in {days} day{'s' if days != 1 else ''}"
    return f"Certificate for {host or 'this site'} expires {when} ({local:%Y-%m-%d %H:%M} {local.tzname()})."


def evaluate_ssl(monitor, outcome, *, now):
    expires_at = outcome.tls_expires_at
    if monitor.tls_expires_at != expires_at or monitor.tls_host != outcome.tls_host:
        monitor.tls_expires_at = expires_at
        monitor.tls_host = outcome.tls_host
        monitor.save(update_fields=["tls_expires_at", "tls_host"])

    warning = _open_warning(monitor, MonitorWarning.Kind.SSL_EXPIRY)
    if expires_at is None:
        # No longer served over HTTPS (or the URL changed); close quietly.
        if warning:
            warning.resolved_at = now
            warning.save(update_fields=["resolved_at"])
        return []

    expiring = expires_at - now <= timedelta(days=settings.SSL_EXPIRY_WARNING_DAYS)
    if expiring and not warning:
        warning = MonitorWarning.objects.create(
            monitor=monitor,
            kind=MonitorWarning.Kind.SSL_EXPIRY,
            opened_at=now,
            certificate_expires_at=expires_at,
            certificate_host=outcome.tls_host,
            detail=_ssl_detail(outcome.tls_host, expires_at, now),
        )
        logger.warning(
            "certificate expiring monitor_id=%s warning_id=%s host=%s expires_at=%s",
            monitor.pk,
            warning.pk,
            outcome.tls_host,
            expires_at.isoformat(),
        )
        return [_queue(warning, NotificationEvent.EventType.WARNING)]
    if expiring and warning:
        if warning.certificate_expires_at != expires_at:
            warning.certificate_expires_at = expires_at
            warning.certificate_host = outcome.tls_host
            warning.detail = _ssl_detail(outcome.tls_host, expires_at, now)
            warning.save(update_fields=["certificate_expires_at", "certificate_host", "detail"])
        return []
    if warning:
        warning.resolved_at = now
        warning.certificate_expires_at = expires_at
        warning.certificate_host = outcome.tls_host
        warning.save(update_fields=["resolved_at", "certificate_expires_at", "certificate_host"])
        logger.info("certificate renewed monitor_id=%s warning_id=%s", monitor.pk, warning.pk)
        return [_queue(warning, NotificationEvent.EventType.WARNING_CLEARED)]
    return []


def evaluate_slow(monitor, *, now):
    warning = _open_warning(monitor, MonitorWarning.Kind.SLOW_RESPONSE)
    if not monitor.slow_alerts_enabled:
        if warning:
            warning.resolved_at = now
            warning.save(update_fields=["resolved_at"])
        return []

    refresh_baseline_if_stale(monitor, now=now)
    threshold = slow_threshold_for(monitor)
    if threshold is None:
        # Not enough history yet and no fixed threshold configured.
        if warning:
            warning.resolved_at = now
            warning.save(update_fields=["resolved_at"])
        return []

    recent_checks = CheckResult.objects.filter(monitor=monitor, agent__isnull=True)
    if monitor.baseline_reset_at:
        recent_checks = recent_checks.filter(checked_at__gte=monitor.baseline_reset_at)
    recent = list(
        recent_checks
        .order_by("-checked_at", "-pk")
        .values_list("success", "response_time_ms")[: settings.SLOW_RESPONSE_WINDOW]
    )
    if len(recent) < settings.SLOW_RESPONSE_WINDOW or not all(
        success and response_ms is not None for success, response_ms in recent
    ):
        # Failures are the outage logic's job; only judge speed on a clean healthy window.
        return []

    median_ms = round(statistics.median(response_ms for _, response_ms in recent))
    if warning is None and median_ms > threshold:
        usual = monitor.latency_baseline_ms
        detail = f"Median of the last {len(recent)} checks is {median_ms} ms (alert threshold {threshold} ms"
        detail += f", usually {usual} ms)." if usual else ")."
        warning = MonitorWarning.objects.create(
            monitor=monitor,
            kind=MonitorWarning.Kind.SLOW_RESPONSE,
            opened_at=now,
            observed_ms=median_ms,
            threshold_ms=threshold,
            baseline_ms=usual,
            detail=detail,
        )
        logger.warning(
            "monitor slow monitor_id=%s warning_id=%s median_ms=%s threshold_ms=%s",
            monitor.pk,
            warning.pk,
            median_ms,
            threshold,
        )
        return [_queue(warning, NotificationEvent.EventType.WARNING)]
    if warning is not None and median_ms <= threshold * SLOW_CLEAR_RATIO:
        warning.resolved_at = now
        warning.observed_ms = median_ms
        warning.save(update_fields=["resolved_at", "observed_ms"])
        logger.info("monitor speed normal monitor_id=%s warning_id=%s median_ms=%s", monitor.pk, warning.pk, median_ms)
        return [_queue(warning, NotificationEvent.EventType.WARNING_CLEARED)]
    if warning is not None and warning.observed_ms != median_ms:
        warning.observed_ms = median_ms
        warning.save(update_fields=["observed_ms"])
    return []


@transaction.atomic
def evaluate_health_warnings(monitor_id, outcome, *, now=None):
    """Open/close warnings after a recorded check. Returns notification event ids to send."""
    now = now or timezone.now()
    monitor = Monitor.objects.select_for_update().filter(pk=monitor_id).first()
    if monitor is None or not outcome.success:
        return []
    return evaluate_ssl(monitor, outcome, now=now) + evaluate_slow(monitor, now=now)


def close_warnings_quietly(monitor, kinds=None, *, now=None):
    """Resolve open warnings without an all-clear, and cancel opening alerts not yet sent.

    Used when warnings stop being meaningful because of a settings change (slow alerts
    turned off, monitor disabled, URL changed), as opposed to the problem going away.
    """
    now = now or timezone.now()
    warnings = MonitorWarning.objects.filter(monitor=monitor, resolved_at__isnull=True)
    if kinds:
        warnings = warnings.filter(kind__in=kinds)
    ids = list(warnings.values_list("pk", flat=True))
    if not ids:
        return 0
    MonitorWarning.objects.filter(pk__in=ids).update(resolved_at=now)
    cancel_unsent_warning_events(ids)
    logger.info("warnings closed by settings change monitor_id=%s warning_ids=%s", monitor.pk, ids)
    return len(ids)


def cancel_unsent_warning_events(warning_ids):
    return NotificationEvent.objects.filter(
        warning_id__in=warning_ids,
        event_type=NotificationEvent.EventType.WARNING,
        status__in=[NotificationEvent.Status.PENDING, NotificationEvent.Status.FAILED],
    ).update(status=NotificationEvent.Status.CANCELLED, claimed_until=None)


def apply_settings_change(monitor, *, url_changed, previous_slow_alerts_enabled, now=None):
    """Bring warnings and the speed baseline in line with a saved monitor."""
    now = now or timezone.now()
    if not monitor.enabled:
        close_warnings_quietly(monitor, now=now)
    elif previous_slow_alerts_enabled and not monitor.slow_alerts_enabled:
        close_warnings_quietly(monitor, [MonitorWarning.Kind.SLOW_RESPONSE], now=now)
    if url_changed:
        # Another target: its speed and certificate have nothing to do with the old one.
        close_warnings_quietly(monitor, now=now)
        Monitor.objects.filter(pk=monitor.pk).update(
            baseline_reset_at=now,
            latency_baseline_ms=None,
            latency_baseline_p95_ms=None,
            latency_baseline_at=None,
            tls_expires_at=None,
            tls_host="",
        )
