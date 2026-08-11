from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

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
        status_label = f"HTTP {incident.last_status_code}" if incident.last_status_code else incident.last_error_type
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
                f"Last response time: {monitor.last_response_time_ms} ms" if monitor.last_response_time_ms is not None else "Last response time: unavailable",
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
                f"HTTP status: {monitor.last_status_code or 'unavailable'}",
                f"Response time: {monitor.last_response_time_ms} ms" if monitor.last_response_time_ms is not None else "Response time: unavailable",
                "",
                f"Incident ID: {incident.pk}",
            ]
        )
        self._send(f"[RECOVERED] {monitor.name}", body)
