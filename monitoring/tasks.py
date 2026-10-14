import logging
import uuid
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from monitoring.models import CheckResult, Incident, NotificationEvent
from monitoring.notifications.email import EmailNotificationProvider
from monitoring.notifications.webpush import WebPushDeliveryError, WebPushNotificationProvider
from monitoring.services.checker import check_http_monitor
from monitoring.services.health_warnings import evaluate_health_warnings
from monitoring.services.scheduler import (
    claim_due_monitors,
    claim_monitor_execution,
    execution_already_recorded,
    release_monitor_execution,
)
from monitoring.services.state_machine import record_check_outcome


logger = logging.getLogger(__name__)


@shared_task(name="monitoring.tasks.dispatch_due_monitors")
def dispatch_due_monitors():
    claims = claim_due_monitors()
    for claim in claims:
        logger.info("scheduler claimed monitor monitor_id=%s scheduled_for=%s", claim.monitor_id, claim.scheduled_for)
        check_monitor.delay(claim.monitor_id, str(claim.execution_id))
    return len(claims)


@shared_task(name="monitoring.tasks.check_monitor", acks_late=True, reject_on_worker_lost=True)
def check_monitor(monitor_id, execution_id=None):
    execution_id = uuid.UUID(str(execution_id)) if execution_id else uuid.uuid4()
    if execution_already_recorded(execution_id):
        return {"status": "duplicate", "monitor_id": monitor_id}
    monitor = claim_monitor_execution(monitor_id)
    if not monitor:
        return {"status": "skipped", "monitor_id": monitor_id}

    logger.info("monitor check started monitor_id=%s execution_id=%s", monitor_id, execution_id)
    try:
        outcome = check_http_monitor(monitor)
        update = record_check_outcome(monitor_id, execution_id, outcome)
        if update.notification_event_id:
            send_notification_event.delay(update.notification_event_id)
        if not update.duplicate:
            _evaluate_warnings(monitor_id, outcome)
        level = logging.INFO if outcome.success else logging.WARNING
        logger.log(
            level,
            "monitor check completed monitor_id=%s success=%s status_code=%s error_type=%s response_time_ms=%s",
            monitor_id,
            outcome.success,
            outcome.status_code,
            outcome.error_type,
            outcome.response_time_ms,
        )
        if update.previous_state != update.current_state:
            if update.current_state == "DOWN":
                logger.warning(
                    "monitor became DOWN incident created monitor_id=%s incident_id=%s",
                    monitor_id,
                    update.incident_id,
                )
            else:
                logger.info(
                    "monitor recovered incident resolved monitor_id=%s incident_id=%s",
                    monitor_id,
                    update.incident_id,
                )
        return {"status": "checked", "success": outcome.success, "state": update.current_state}
    except Exception:
        logger.exception("monitoring system internal failure monitor_id=%s execution_id=%s", monitor_id, execution_id)
        raise
    finally:
        release_monitor_execution(monitor_id, monitor.execution_lock_token)


def _evaluate_warnings(monitor_id, outcome):
    """Certificate and slow-response warnings. Failures here never affect UP/DOWN state."""
    try:
        event_ids = evaluate_health_warnings(monitor_id, outcome)
    except Exception:
        logger.exception("health warning evaluation failed monitor_id=%s", monitor_id)
        return
    for event_id in event_ids:
        send_notification_event.delay(event_id)


def _claim_notification_event(event_id):
    now = timezone.now()
    with transaction.atomic():
        event = (
            # Lock only the event row: incident/warning are nullable, so they are outer joins.
            NotificationEvent.objects.select_for_update(of=("self",))
            .select_related("incident__monitor", "warning__monitor")
            .filter(pk=event_id)
            .first()
        )
        if not event or event.status in {
            NotificationEvent.Status.SENT,
            NotificationEvent.Status.FALLBACK,
            NotificationEvent.Status.CANCELLED,
        }:
            return None
        if (
            event.event_type == NotificationEvent.EventType.WARNING
            and event.warning is not None
            and event.warning.resolved_at is not None
        ):
            # The warning is already over (fixed, or closed by a settings change) and
            # its opening alert never went out: telling the user now would be stale.
            event.status = NotificationEvent.Status.CANCELLED
            event.claimed_until = None
            event.save(update_fields=["status", "claimed_until"])
            return None
        if event.status == NotificationEvent.Status.PROCESSING and event.claimed_until and event.claimed_until > now:
            return None
        event.status = NotificationEvent.Status.PROCESSING
        event.claimed_until = now + timedelta(minutes=2)
        event.attempts += 1
        event.save(update_fields=["status", "claimed_until", "attempts"])
        return event


@shared_task(name="monitoring.tasks.send_notification_event")
def send_notification_event(event_id):
    event = _claim_notification_event(event_id)
    if not event:
        return {"status": "skipped", "event_id": event_id}

    if event.provider == "email":
        provider = EmailNotificationProvider()
    elif event.provider == "webpush":
        provider = WebPushNotificationProvider()
    else:
        provider = None
    try:
        if provider is None:
            raise RuntimeError(f"Unknown notification provider: {event.provider}")
        if event.event_type == NotificationEvent.EventType.DOWN:
            provider.send_down_alert(event.incident)
        elif event.event_type == NotificationEvent.EventType.RECOVERY:
            provider.send_recovery_alert(event.incident)
        elif event.event_type == NotificationEvent.EventType.WARNING:
            provider.send_warning_alert(event.warning)
        else:
            provider.send_warning_cleared(event.warning)
    except Exception as exc:
        if event.provider == "webpush":
            return _fall_back_to_email(event, exc)
        logger.exception(
            "notification failed event_id=%s incident_id=%s provider=%s",
            event.pk,
            event.incident_id,
            event.provider,
        )
        with transaction.atomic():
            failed = NotificationEvent.objects.select_for_update().get(pk=event.pk)
            failed.mark_retry(exc)
            failed.save(
                update_fields=["status", "attempted_at", "claimed_until", "error_message", "next_attempt_at"]
            )
        return {"status": "failed", "event_id": event_id}

    now = timezone.now()
    with transaction.atomic():
        sent = NotificationEvent.objects.select_for_update().get(pk=event.pk)
        sent.status = NotificationEvent.Status.SENT
        sent.sent_at = now
        sent.attempted_at = now
        sent.claimed_until = None
        sent.error_message = ""
        sent.save(update_fields=["status", "sent_at", "attempted_at", "claimed_until", "error_message"])
        if sent.event_type == NotificationEvent.EventType.DOWN:
            Incident.objects.filter(pk=sent.incident_id, down_alert_sent_at__isnull=True).update(down_alert_sent_at=now)
        elif sent.event_type == NotificationEvent.EventType.RECOVERY:
            Incident.objects.filter(pk=sent.incident_id, recovery_alert_sent_at__isnull=True).update(
                recovery_alert_sent_at=now
            )
    logger.info(
        "notification sent event_id=%s incident_id=%s warning_id=%s provider=%s event_type=%s",
        event.pk,
        event.incident_id,
        event.warning_id,
        event.provider,
        event.event_type,
    )
    return {"status": "sent", "event_id": event_id}


def _fall_back_to_email(event, error):
    """Terminally close a push attempt and queue the idempotent email event."""

    now = timezone.now()
    with transaction.atomic():
        push_event = NotificationEvent.objects.select_for_update().get(pk=event.pk)
        push_event.status = NotificationEvent.Status.FALLBACK
        push_event.attempted_at = now
        push_event.claimed_until = None
        push_event.error_message = str(error)[:1000]
        push_event.save(update_fields=["status", "attempted_at", "claimed_until", "error_message"])
        email_event, _ = NotificationEvent.objects.get_or_create(
            incident_id=push_event.incident_id,
            warning_id=push_event.warning_id,
            event_type=push_event.event_type,
            provider="email",
        )
        transaction.on_commit(lambda: send_notification_event.delay(email_event.pk))
    logger.warning(
        "web push unavailable; email fallback queued event_id=%s incident_id=%s fallback_event_id=%s error_type=%s",
        event.pk,
        event.incident_id,
        email_event.pk,
        type(error).__name__,
    )
    return {"status": "fallback", "event_id": event.pk, "fallback_event_id": email_event.pk}


@shared_task(name="monitoring.tasks.send_test_webpush")
def send_test_webpush(user_id):
    from django.contrib.auth import get_user_model

    user = get_user_model().objects.filter(pk=user_id, is_active=True).first()
    if not user:
        return {"status": "skipped"}
    try:
        accepted = WebPushNotificationProvider().send_test_alert(user)
    except WebPushDeliveryError as exc:
        logger.warning("test web push failed user_id=%s error=%s", user_id, exc)
        return {"status": "failed"}
    logger.info("test web push sent user_id=%s accepted=%s", user_id, accepted)
    return {"status": "sent", "accepted": accepted}


@shared_task(name="monitoring.tasks.dispatch_pending_notifications")
def dispatch_pending_notifications():
    now = timezone.now()
    ids = list(
        NotificationEvent.objects.filter(
            Q(status__in=[NotificationEvent.Status.PENDING, NotificationEvent.Status.FAILED])
            | Q(status=NotificationEvent.Status.PROCESSING, claimed_until__lt=now),
            next_attempt_at__lte=now,
        ).values_list("pk", flat=True)[:100]
    )
    for event_id in ids:
        send_notification_event.delay(event_id)
    return len(ids)


@shared_task(name="monitoring.tasks.cleanup_old_check_results")
def cleanup_old_check_results():
    cutoff = timezone.now() - timedelta(days=settings.CHECK_RESULT_RETENTION_DAYS)
    deleted, _ = CheckResult.objects.filter(checked_at__lt=cutoff).delete()
    logger.info("old check results cleaned deleted=%s cutoff=%s", deleted, cutoff)
    return deleted
