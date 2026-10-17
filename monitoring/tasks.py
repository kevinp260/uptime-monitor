import logging
import uuid
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from monitoring.models import CheckResult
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
        # Alerts are queued with kvn-notify inside the state change and sent after it commits.
        update = record_check_outcome(monitor_id, execution_id, outcome)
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
        evaluate_health_warnings(monitor_id, outcome)
    except Exception:
        logger.exception("health warning evaluation failed monitor_id=%s", monitor_id)


@shared_task(name="monitoring.tasks.cleanup_old_check_results")
def cleanup_old_check_results():
    cutoff = timezone.now() - timedelta(days=settings.CHECK_RESULT_RETENTION_DAYS)
    deleted, _ = CheckResult.objects.filter(checked_at__lt=cutoff).delete()
    logger.info("old check results cleaned deleted=%s cutoff=%s", deleted, cutoff)
    return deleted
