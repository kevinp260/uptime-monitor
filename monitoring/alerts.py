"""Outage and warning alerts, sent through kvn-notify.

The state machine and the warning logic decide *when* an alert is due and call the
``queue_*`` functions below. kvn-notify then delivers it: a push to every device of
every user who turned notifications on, and, only if no device accepts the push, an
email to ``ALERT_EMAIL_TO``. Without Web Push the email goes out directly.

Everything is queued inside the caller's transaction and sent after it commits.
"""

import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.dispatch import receiver
from django.urls import reverse
from django.utils import timezone

from kvn_notify import cancel, notify
from kvn_notify.signals import delivery_sent
from monitoring.models import Incident, MonitorWarning


logger = logging.getLogger(__name__)

DOWN = "monitor.down"
RECOVERED = "monitor.recovered"
WARNING = "monitor.warning"
WARNING_CLEARED = "monitor.warning_cleared"


# --- Text ---------------------------------------------------------------------


def _format_time(value):
    local = timezone.localtime(value)
    return f"{local:%Y-%m-%d %H:%M:%S} {timezone.get_current_timezone_name()}"


def _duration_text(duration, *, short=False):
    total_seconds = max(0, round(duration.total_seconds()))
    prefix = "about" if short else "approximately"
    if total_seconds < 120:
        return f"{prefix} {total_seconds} seconds"
    minutes = round(total_seconds / 60)
    if minutes < 120:
        return f"{prefix} {minutes} minutes"
    return f"{prefix} {round(minutes / 60, 1):g} hours"


def _first_set(*values):
    """The first value that is not None (incident data first, then the monitor's)."""
    return next((v for v in values if v is not None), None)


def _ms_line(label, value):
    return f"{label}: {value} ms" if value is not None else f"{label}: unavailable"


def _days_left(expires_at):
    return max(0, int((expires_at - timezone.now()).total_seconds() // 86400))


def _plural_days(days):
    return f"{days} day{'s' if days != 1 else ''}"


def down_content(incident):
    monitor = incident.monitor
    cause = incident.last_error_message or incident.initial_error_message or "Health check failed"
    if incident.last_error_type == "CONTENT_ERROR":
        status_label = "content check failed"
    elif incident.last_status_code:
        status_label = f"HTTP {incident.last_status_code}"
    else:
        status_label = incident.last_error_type
    several_locations = "," in incident.detected_from
    return {
        "title": f"[DOWN] {monitor.name}",
        "body": (f"{cause} (from {incident.detected_from})" if several_locations else cause)[:220],
        "subject": f"[DOWN] {monitor.name}" + (f" — {status_label}" if status_label else ""),
        "lines": [
            f"{monitor.name} is unavailable.",
            "",
            f"URL: {monitor.url}",
            "Status: DOWN",
            f"Error: {cause}",
            f"Detected: {_format_time(incident.detected_at)}",
            f"First failed check: {_format_time(incident.started_at)}",
            f"Confirmed failures: {incident.failure_count}",
            *([f"Failing from: {incident.detected_from}"] if several_locations else []),
            _ms_line(
                "Last response time", _first_set(incident.last_response_time_ms, monitor.last_response_time_ms)
            ),
            "",
            f"Incident ID: {incident.pk}",
        ],
    }


def recovery_content(incident):
    monitor = incident.monitor
    recovered_at = incident.resolved_at or timezone.now()
    downtime = recovered_at - incident.started_at
    status_code = _first_set(incident.recovery_status_code, monitor.last_status_code) or "unavailable"
    seen_from = "," in incident.detected_from and incident.recovered_from
    return {
        "title": f"[RECOVERED] {monitor.name}",
        "body": f"Responding normally after {_duration_text(downtime, short=True)}.",
        "subject": f"[RECOVERED] {monitor.name}",
        "lines": [
            f"{monitor.name} is responding normally again.",
            "",
            f"URL: {monitor.url}",
            "Status: UP",
            f"Recovered: {_format_time(recovered_at)}",
            f"Downtime: {_duration_text(downtime)}",
            f"HTTP status: {status_code}",
            _ms_line(
                "Response time", _first_set(incident.recovery_response_time_ms, monitor.last_response_time_ms)
            ),
            *([f"Seen from: {incident.recovered_from}"] if seen_from else []),
            "",
            f"Incident ID: {incident.pk}",
        ],
    }


def warning_content(warning):
    monitor = warning.monitor
    if warning.kind == MonitorWarning.Kind.SSL_EXPIRY:
        days = _days_left(warning.certificate_expires_at)
        host = warning.certificate_host or "this site"
        content = {
            "title": f"[SSL EXPIRING] {monitor.name}",
            "body": f"Certificate for {host} expires in {_plural_days(days)}.",
            "subject": f"[SSL EXPIRING] {monitor.name} — {_plural_days(days)} left",
            "lines": [
                f"The TLS certificate for {monitor.name} expires soon.",
                "",
                f"URL: {monitor.url}",
                f"Certificate host: {warning.certificate_host or 'unknown'}",
                f"Expires: {_format_time(warning.certificate_expires_at)}",
                "",
                "Renew it before then: once it lapses, browsers and this monitor will",
                "reject the connection and the site will be reported DOWN.",
            ],
        }
    else:
        usual = f" (usually {warning.baseline_ms} ms)" if warning.baseline_ms else ""
        content = {
            "title": f"[SLOW] {monitor.name}",
            "body": f"Still up, but responding in {warning.observed_ms} ms{usual}.",
            "subject": f"[SLOW] {monitor.name} — {warning.observed_ms} ms",
            "lines": [
                f"{monitor.name} is still up, but responding much more slowly than usual.",
                "",
                f"URL: {monitor.url}",
                f"Recent median response: {warning.observed_ms} ms",
                f"Alert threshold: {warning.threshold_ms} ms",
                f"Usual (7-day median): {warning.baseline_ms} ms"
                if warning.baseline_ms
                else "Usual: not enough history",
                f"Detected: {_format_time(warning.opened_at)}",
            ],
        }
    content["lines"] += ["", f"Warning ID: {warning.pk}"]
    content["body"] = content["body"][:220]
    return content


def warning_cleared_content(warning):
    monitor = warning.monitor
    if warning.kind == MonitorWarning.Kind.SSL_EXPIRY:
        content = {
            "title": f"[SSL RENEWED] {monitor.name}",
            "body": "The certificate has been renewed.",
            "subject": f"[SSL RENEWED] {monitor.name}",
            "lines": [
                f"The TLS certificate for {monitor.name} has been renewed.",
                "",
                f"URL: {monitor.url}",
                f"New expiry: {_format_time(warning.certificate_expires_at)}",
            ],
        }
    else:
        resolved_at = warning.resolved_at or timezone.now()
        content = {
            "title": f"[SPEED NORMAL] {monitor.name}",
            "body": f"Responding in {warning.observed_ms} ms again.",
            "subject": f"[SPEED NORMAL] {monitor.name}",
            "lines": [
                f"{monitor.name} is responding at its usual speed again.",
                "",
                f"URL: {monitor.url}",
                f"Recent median response: {warning.observed_ms} ms",
                f"Slow for: {_duration_text(resolved_at - warning.opened_at)}",
            ],
        }
    content["lines"] += ["", f"Warning ID: {warning.pk}"]
    return content


# --- Sending -----------------------------------------------------------------


def alert_users():
    """Everyone who turned notifications on for at least one device."""
    return (
        get_user_model()
        .objects.filter(is_active=True, kvn_push_subscriptions__active=True)
        .distinct()
    )


def alert_email_recipients():
    return list(settings.ALERT_EMAIL_TO) if settings.EMAIL_ENABLED else []


def _send(type_key, content, *, url, tag, dedupe_key, data):
    context = {**content, "url": url, "tag": tag}
    if settings.WEB_PUSH_ENABLED:
        notify(
            alert_users(),
            type_key,
            context,
            dedupe_key=dedupe_key,
            data=data,
            fallback_recipients=alert_email_recipients(),
        )
    elif alert_email_recipients():
        notify(alert_email_recipients(), type_key, context, channels=["email"], dedupe_key=dedupe_key, data=data)
    else:
        logger.warning("alert not sent: neither Web Push nor email is enabled type=%s key=%s", type_key, dedupe_key)


def _incident_key(incident, type_key):
    return f"incident-{incident.pk}-{'down' if type_key == DOWN else 'recovery'}"


def _warning_key(warning, type_key):
    return f"warning-{warning.pk}-{'open' if type_key == WARNING else 'cleared'}"


def queue_down_alert(incident):
    _send(
        DOWN,
        down_content(incident),
        url=reverse("monitoring:monitor_detail", args=[incident.monitor_id]),
        tag=f"incident-{incident.pk}",
        dedupe_key=_incident_key(incident, DOWN),
        data={"incident_id": incident.pk},
    )
    return DOWN


def queue_recovery_alert(incident):
    _send(
        RECOVERED,
        recovery_content(incident),
        url=reverse("monitoring:monitor_detail", args=[incident.monitor_id]),
        tag=f"incident-{incident.pk}",  # replaces the DOWN notification on the device
        dedupe_key=_incident_key(incident, RECOVERED),
        data={"incident_id": incident.pk},
    )
    return RECOVERED


def queue_warning_alert(warning):
    _send(
        WARNING,
        warning_content(warning),
        url=reverse("monitoring:monitor_detail", args=[warning.monitor_id]),
        tag=f"warning-{warning.pk}",
        dedupe_key=_warning_key(warning, WARNING),
        data={"warning_id": warning.pk},
    )
    return WARNING


def queue_warning_cleared(warning):
    # An opening alert still waiting to go out is stale now.
    cancel_warning_alerts([warning.pk])
    _send(
        WARNING_CLEARED,
        warning_cleared_content(warning),
        url=reverse("monitoring:monitor_detail", args=[warning.monitor_id]),
        tag=f"warning-{warning.pk}",
        dedupe_key=_warning_key(warning, WARNING_CLEARED),
        data={"warning_id": warning.pk},
    )
    return WARNING_CLEARED


def cancel_down_alert(incident):
    """Stop a DOWN alert that has not gone out yet (monitoring was turned off)."""
    return cancel(DOWN, dedupe_key=_incident_key(incident, DOWN))


def cancel_warning_alerts(warning_ids):
    """Stop opening alerts that have not gone out yet for warnings that are over."""
    return sum(cancel(WARNING, dedupe_key=f"warning-{pk}-open") for pk in warning_ids)


# --- When an alert reaches someone ---------------------------------------------


@receiver(delivery_sent)
def record_alert_sent(sender, delivery, **kwargs):
    """Keep "DOWN/recovery alert sent at" on the incident: the first delivery that
    reached anyone, by push or by the fallback email."""
    notification = delivery.notification
    incident_id = (notification.data or {}).get("incident_id")
    if not incident_id:
        return
    field = {DOWN: "down_alert_sent_at", RECOVERED: "recovery_alert_sent_at"}.get(notification.type)
    if field:
        Incident.objects.filter(pk=incident_id, **{f"{field}__isnull": True}).update(
            **{field: delivery.sent_at or timezone.now()}
        )
