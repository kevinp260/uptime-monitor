"""Test helpers for alerts sent through kvn-notify."""

from django.test import override_settings

from kvn_notify.dispatch import process_due
from kvn_notify.models import Notification
from monitoring.alerts import DOWN, RECOVERED, WARNING, WARNING_CLEARED  # noqa: F401  re-exported

# Email alerts to one address, collected in django.core.mail.outbox.
email_alerts = override_settings(
    EMAIL_ENABLED=True,
    ALERT_EMAIL_TO=["owner@example.com"],
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)


def alerts(type_key=None):
    """Alerts queued so far (one per recipient), oldest first."""
    queryset = Notification.objects.order_by("created_at")
    return queryset.filter(type=type_key) if type_key else queryset


def alert_types():
    return list(alerts().values_list("type", flat=True))


def send_queued_alerts():
    """Deliver everything queued, as the Celery task would after the commit."""
    return process_due()
