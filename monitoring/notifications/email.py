from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from monitoring.models import MonitorWarning

from .base import NotificationProvider


def _format_time(value):
    local = timezone.localtime(value)
    return f"{local:%Y-%m-%d %H:%M:%S} {timezone.get_current_timezone_name()}"


def _duration_text(duration):
    total_seconds = max(0, round(duration.total_seconds()))
    if total_seconds < 120:
        return f"approximately {total_seconds} seconds"
    minutes = round(total_seconds / 60)
    if minutes < 120:
        return f"approximately {minutes} minutes"
    hours = round(minutes / 60, 1)
    return f"approximately {hours:g} hours"


def _first_set(*values):
    """The first value that is not None (incident data first, then the monitor's)."""
    return next((v for v in values if v is not None), None)


def _ms_line(label, value):
    return f"{label}: {value} ms" if value is not None else f"{label}: unavailable"


class EmailNotificationProvider(NotificationProvider):
    def _send(self, subject, message):
        if not settings.EMAIL_ENABLED:
            raise RuntimeError("Email notifications are disabled")
        if not settings.ALERT_EMAIL_TO:
            raise RuntimeError("ALERT_EMAIL_TO is empty")
        send_mail(
            subject,
            message,
            settings.DEFAULT_FROM_EMAIL,
            settings.ALERT_EMAIL_TO,
            fail_silently=False,
        )

    def send_down_alert(self, incident):
        monitor = incident.monitor
        cause = incident.last_error_message or incident.initial_error_message or "Health check failed"
        if incident.last_error_type == "CONTENT_ERROR":
            status_label = "content check failed"
        elif incident.last_status_code:
            status_label = f"HTTP {incident.last_status_code}"
        else:
            status_label = incident.last_error_type
        subject = f"[DOWN] {monitor.name}" + (f" — {status_label}" if status_label else "")
        body = "\n".join(
            [
                f"{monitor.name} is unavailable.",
                "",
                f"URL: {monitor.url}",
                "Status: DOWN",
                f"Error: {cause}",
                f"Detected: {_format_time(incident.detected_at)}",
                f"First failed check: {_format_time(incident.started_at)}",
                f"Confirmed failures: {incident.failure_count}",
                *([f"Failing from: {incident.detected_from}"] if "," in incident.detected_from else []),
                _ms_line("Last response time", _first_set(incident.last_response_time_ms, monitor.last_response_time_ms)),
                "",
                f"Incident ID: {incident.pk}",
            ]
        )
        self._send(subject, body)

    def send_recovery_alert(self, incident):
        monitor = incident.monitor
        recovered_at = incident.resolved_at or timezone.now()
        body = "\n".join(
            [
                f"{monitor.name} is responding normally again.",
                "",
                f"URL: {monitor.url}",
                "Status: UP",
                f"Recovered: {_format_time(recovered_at)}",
                f"Downtime: {_duration_text(recovered_at - incident.started_at)}",
                f"HTTP status: {_first_set(incident.recovery_status_code, monitor.last_status_code) or 'unavailable'}",
                _ms_line("Response time", _first_set(incident.recovery_response_time_ms, monitor.last_response_time_ms)),
                *([f"Seen from: {incident.recovered_from}"] if "," in incident.detected_from and incident.recovered_from else []),
                "",
                f"Incident ID: {incident.pk}",
            ]
        )
        self._send(f"[RECOVERED] {monitor.name}", body)

    def send_warning_alert(self, warning):
        monitor = warning.monitor
        if warning.kind == MonitorWarning.Kind.SSL_EXPIRY:
            days = max(0, int((warning.certificate_expires_at - timezone.now()).total_seconds() // 86400))
            subject = f"[SSL EXPIRING] {monitor.name} — {days} day{'s' if days != 1 else ''} left"
            lines = [
                f"The TLS certificate for {monitor.name} expires soon.",
                "",
                f"URL: {monitor.url}",
                f"Certificate host: {warning.certificate_host or 'unknown'}",
                f"Expires: {_format_time(warning.certificate_expires_at)}",
                "",
                "Renew it before then: once it lapses, browsers and this monitor will",
                "reject the connection and the site will be reported DOWN.",
            ]
        else:
            subject = f"[SLOW] {monitor.name} — {warning.observed_ms} ms"
            lines = [
                f"{monitor.name} is still up, but responding much more slowly than usual.",
                "",
                f"URL: {monitor.url}",
                f"Recent median response: {warning.observed_ms} ms",
                f"Alert threshold: {warning.threshold_ms} ms",
                f"Usual (7-day median): {warning.baseline_ms} ms" if warning.baseline_ms else "Usual: not enough history",
                f"Detected: {_format_time(warning.opened_at)}",
            ]
        lines += ["", f"Warning ID: {warning.pk}"]
        self._send(subject, "\n".join(lines))

    def send_warning_cleared(self, warning):
        monitor = warning.monitor
        if warning.kind == MonitorWarning.Kind.SSL_EXPIRY:
            subject = f"[SSL RENEWED] {monitor.name}"
            lines = [
                f"The TLS certificate for {monitor.name} has been renewed.",
                "",
                f"URL: {monitor.url}",
                f"New expiry: {_format_time(warning.certificate_expires_at)}",
            ]
        else:
            resolved_at = warning.resolved_at or timezone.now()
            subject = f"[SPEED NORMAL] {monitor.name}"
            lines = [
                f"{monitor.name} is responding at its usual speed again.",
                "",
                f"URL: {monitor.url}",
                f"Recent median response: {warning.observed_ms} ms",
                f"Slow for: {_duration_text(resolved_at - warning.opened_at)}",
            ]
        lines += ["", f"Warning ID: {warning.pk}"]
        self._send(subject, "\n".join(lines))
