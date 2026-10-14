import json
import logging
from urllib.parse import urlsplit

from django.conf import settings
from django.urls import reverse
from django.utils import timezone
from pywebpush import WebPushException, webpush

from monitoring.models import MonitorWarning, PushSubscription
from monitoring.services.url_safety import UnsafeTargetError, validate_target_url

from .base import NotificationProvider


logger = logging.getLogger(__name__)


class WebPushDeliveryError(RuntimeError):
    """Raised when no active browser accepted a push notification."""


def _duration_text(duration):
    seconds = max(0, round(duration.total_seconds()))
    if seconds < 120:
        return f"about {seconds} seconds"
    minutes = round(seconds / 60)
    if minutes < 120:
        return f"about {minutes} minutes"
    return f"about {round(minutes / 60, 1):g} hours"


class WebPushNotificationProvider(NotificationProvider):
    def _send_payload(self, payload, *, owner=None):
        if not settings.WEB_PUSH_ENABLED:
            raise WebPushDeliveryError("Web Push is disabled")

        subscriptions = PushSubscription.objects.filter(active=True)
        if owner is not None:
            subscriptions = subscriptions.filter(owner=owner)

        accepted = 0
        attempted = 0
        for subscription in subscriptions.iterator():
            attempted += 1
            try:
                if urlsplit(subscription.endpoint).scheme != "https":
                    raise UnsafeTargetError("Push endpoint does not use HTTPS")
                # Resolve again immediately before the outbound request so a
                # stored hostname cannot be rebound to an internal address.
                validate_target_url(subscription.endpoint, resolve=True, allow_private=False)
                webpush(
                    subscription_info={
                        "endpoint": subscription.endpoint,
                        "keys": {"p256dh": subscription.p256dh, "auth": subscription.auth},
                    },
                    data=json.dumps(payload, separators=(",", ":")),
                    vapid_private_key=settings.VAPID_PRIVATE_KEY,
                    vapid_claims={"sub": settings.VAPID_SUBJECT},
                    ttl=3600,
                    timeout=settings.WEB_PUSH_TIMEOUT,
                )
                accepted += 1
            except WebPushException as exc:
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                if status_code in {404, 410}:
                    PushSubscription.objects.filter(pk=subscription.pk, active=True).update(
                        active=False,
                        disabled_at=timezone.now(),
                    )
                logger.warning(
                    "web push delivery rejected subscription_id=%s status_code=%s",
                    subscription.pk,
                    status_code or "unknown",
                )
            except Exception as exc:
                logger.warning(
                    "web push delivery failed subscription_id=%s error_type=%s",
                    subscription.pk,
                    type(exc).__name__,
                )

        if accepted == 0:
            detail = "No active push subscriptions" if attempted == 0 else "All push deliveries failed"
            raise WebPushDeliveryError(detail)
        return accepted

    def send_down_alert(self, incident):
        cause = incident.last_error_message or incident.initial_error_message or "Health check failed"
        if "," in incident.detected_from:
            cause = f"{cause} (from {incident.detected_from})"
        payload = {
            "title": f"[DOWN] {incident.monitor.name}",
            "body": cause[:220],
            "tag": f"incident-{incident.pk}",
            "url": reverse("monitoring:monitor_detail", args=[incident.monitor_id]),
            "icon": "/static/icons/uptime-192.png",
            "badge": "/static/icons/uptime-32.png",
        }
        return self._send_payload(payload)

    def send_recovery_alert(self, incident):
        recovered_at = incident.resolved_at or timezone.now()
        payload = {
            "title": f"[RECOVERED] {incident.monitor.name}",
            "body": f"Responding normally after {_duration_text(recovered_at - incident.started_at)}.",
            "tag": f"incident-{incident.pk}",
            "url": reverse("monitoring:monitor_detail", args=[incident.monitor_id]),
            "icon": "/static/icons/uptime-192.png",
            "badge": "/static/icons/uptime-32.png",
        }
        return self._send_payload(payload)

    def _warning_payload(self, warning, title, body):
        return {
            "title": title,
            "body": body[:220],
            "tag": f"warning-{warning.pk}",
            "url": reverse("monitoring:monitor_detail", args=[warning.monitor_id]),
            "icon": "/static/icons/uptime-192.png",
            "badge": "/static/icons/uptime-32.png",
        }

    def send_warning_alert(self, warning):
        name = warning.monitor.name
        if warning.kind == MonitorWarning.Kind.SSL_EXPIRY:
            days = max(0, int((warning.certificate_expires_at - timezone.now()).total_seconds() // 86400))
            payload = self._warning_payload(
                warning,
                f"[SSL EXPIRING] {name}",
                f"Certificate for {warning.certificate_host or 'this site'} expires in {days} day{'s' if days != 1 else ''}.",
            )
        else:
            usual = f" (usually {warning.baseline_ms} ms)" if warning.baseline_ms else ""
            payload = self._warning_payload(
                warning, f"[SLOW] {name}", f"Still up, but responding in {warning.observed_ms} ms{usual}."
            )
        return self._send_payload(payload)

    def send_warning_cleared(self, warning):
        name = warning.monitor.name
        if warning.kind == MonitorWarning.Kind.SSL_EXPIRY:
            payload = self._warning_payload(warning, f"[SSL RENEWED] {name}", "The certificate has been renewed.")
        else:
            payload = self._warning_payload(
                warning, f"[SPEED NORMAL] {name}", f"Responding in {warning.observed_ms} ms again."
            )
        return self._send_payload(payload)

    def send_test_alert(self, owner):
        return self._send_payload(
            {
                "title": "Uptime Monitor notifications are ready",
                "body": "This device can receive DOWN and RECOVERY alerts.",
                "tag": "push-test",
                "url": reverse("monitoring:notification_settings"),
                "icon": "/static/icons/uptime-192.png",
                "badge": "/static/icons/uptime-32.png",
            },
            owner=owner,
        )
