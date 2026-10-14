"""JSON API for remote agents (the Go checker).

Authentication is a per-agent bearer token; there are no cookies, sessions or CSRF.
The wire format is pinned by the fixtures in ``agent/testdata/contract/``, which the
Django and Go test suites both check against.

    GET  /api/agent/v1/config   -> which monitors to check and how (ETag / 304 aware)
    POST /api/agent/v1/results  -> a batch of check results
"""

import hashlib
import json
import logging
import uuid
from datetime import timedelta
from functools import wraps

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from monitoring.models import Agent, CheckResult, Monitor
from monitoring.services.checker import MAX_REDIRECTS, USER_AGENT, CheckOutcome
from monitoring.services.state_machine import record_check_outcome


logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
LAST_SEEN_RESOLUTION = timedelta(seconds=30)
SUBMIT_INTERVAL_SECONDS = 10
ERROR_TYPES = {choice for choice, _ in CheckResult.ErrorType.choices}


def _error(message, status):
    response = JsonResponse({"error": message}, status=status)
    if status == 401:
        response["WWW-Authenticate"] = 'Bearer realm="uptime-agent"'
    return response


def agent_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        header = request.headers.get("Authorization", "")
        scheme, _, token = header.partition(" ")
        agent = Agent.for_token(token.strip()) if scheme.lower() == "bearer" else None
        if agent is None:
            return _error("A valid agent token is required.", 401)
        now = timezone.now()
        version = request.headers.get("User-Agent", "")[:80]
        if not agent.last_seen_at or now - agent.last_seen_at >= LAST_SEEN_RESOLUTION or agent.last_version != version:
            Agent.objects.filter(pk=agent.pk).update(last_seen_at=now, last_version=version)
        request.agent = agent
        return view(request, *args, **kwargs)

    return wrapper


def monitor_config(monitor):
    return {
        "id": monitor.pk,
        "name": monitor.name,
        "url": monitor.url,
        "interval_seconds": monitor.interval_seconds,
        "timeout_seconds": monitor.timeout_seconds,
        "expected_status_min": monitor.expected_status_min,
        "expected_status_max": monitor.expected_status_max,
        "follow_redirects": monitor.follow_redirects,
        "keyword_present": monitor.keyword_present,
        "keyword_absent": monitor.keyword_absent,
        "json_path": monitor.json_path,
        "json_expected": monitor.json_expected,
    }


def build_config(agent):
    return {
        "schema_version": SCHEMA_VERSION,
        "agent": {"name": agent.name},
        "poll_interval_seconds": settings.AGENT_CONFIG_POLL_SECONDS,
        "submit_interval_seconds": SUBMIT_INTERVAL_SECONDS,
        "max_batch_size": settings.AGENT_MAX_BATCH,
        "user_agent": f"{USER_AGENT} (agent: {agent.name})",
        "allow_private_targets": settings.ALLOW_PRIVATE_TARGETS,
        "content_max_bytes": settings.CONTENT_CHECK_MAX_BYTES,
        "max_redirects": MAX_REDIRECTS,
        "monitors": [monitor_config(m) for m in Monitor.objects.filter(enabled=True).order_by("pk")],
    }


@csrf_exempt
@require_GET
@agent_required
def agent_config(request):
    body = json.dumps(build_config(request.agent), separators=(",", ":"), sort_keys=True).encode()
    etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
    if request.headers.get("If-None-Match") == etag:
        response = HttpResponse(status=304)
    else:
        response = HttpResponse(body, content_type="application/json")
    response["ETag"] = etag
    response["Cache-Control"] = "no-store"
    return response


class ResultError(ValueError):
    pass


def _optional_int(item, key, low, high):
    value = item.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ResultError(f"{key} must be an integer between {low} and {high} or null")
    return value


def _optional_str(item, key, limit):
    value = item.get(key, "")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ResultError(f"{key} must be a string")
    return value[:limit]


def _timestamp(item, key, *, required):
    raw = item.get(key)
    if raw in (None, ""):
        if required:
            raise ResultError(f"{key} is required")
        return None
    value = parse_datetime(raw) if isinstance(raw, str) else None
    if value is None or value.tzinfo is None:
        raise ResultError(f"{key} must be an RFC 3339 timestamp with a timezone")
    return value


def parse_result(item, now):
    """Validate one result object and return (monitor_id, check_id, checked_at, CheckOutcome)."""
    if not isinstance(item, dict):
        raise ResultError("each result must be an object")
    try:
        check_id = uuid.UUID(str(item.get("check_id", "")))
    except ValueError:
        raise ResultError("check_id must be a UUID") from None
    monitor_id = item.get("monitor_id")
    if isinstance(monitor_id, bool) or not isinstance(monitor_id, int):
        raise ResultError("monitor_id must be an integer")
    success = item.get("success")
    if not isinstance(success, bool):
        raise ResultError("success must be true or false")

    checked_at = _timestamp(item, "checked_at", required=True)
    if checked_at < now - timedelta(seconds=settings.AGENT_MAX_RESULT_AGE_SECONDS):
        raise ResultError("checked_at is too old")
    if checked_at > now + timedelta(minutes=2):
        raise ResultError("checked_at is in the future; check the agent's clock")
    checked_at = min(checked_at, now)

    error_type = _optional_str(item, "error_type", 32)
    error_message = _optional_str(item, "error_message", 1000)
    if success and (error_type or error_message):
        raise ResultError("a successful result must not have error_type or error_message")
    if not success and error_type not in ERROR_TYPES:
        raise ResultError(f"error_type must be one of {', '.join(sorted(ERROR_TYPES))}")

    outcome = CheckOutcome(
        success=success,
        status_code=_optional_int(item, "status_code", 100, 599),
        response_time_ms=_optional_int(item, "response_time_ms", 0, 600_000),
        error_type=error_type if not success else "",
        error_message=error_message or ("" if success else "Check failed"),
        final_url=_optional_str(item, "final_url", 2048),
        tls_expires_at=_timestamp(item, "tls_expires_at", required=False),
        tls_host=_optional_str(item, "tls_host", 253),
    )
    return monitor_id, check_id, checked_at, outcome


def _queue_notification(event_id):
    from monitoring.tasks import send_notification_event

    try:
        send_notification_event.delay(event_id)
    except Exception:
        # The periodic dispatcher retries pending events, so a broker hiccup is not fatal.
        logger.warning("could not queue notification event_id=%s; dispatcher will retry", event_id)


@csrf_exempt
@require_POST
@agent_required
def agent_results(request):
    try:
        payload = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return _error("Request body must be valid JSON.", 400)
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list):
        return _error('Expected an object with a "results" list.', 400)
    if len(results) > settings.AGENT_MAX_BATCH:
        return _error(f"At most {settings.AGENT_MAX_BATCH} results per request.", 413)

    agent = request.agent
    now = timezone.now()
    enabled_ids = set(Monitor.objects.filter(enabled=True).values_list("pk", flat=True))
    accepted = duplicates = 0
    rejected = []
    for index, item in enumerate(results):
        try:
            monitor_id, check_id, checked_at, outcome = parse_result(item, now)
            if monitor_id not in enabled_ids:
                raise ResultError("monitor does not exist or is disabled")
        except ResultError as exc:
            check_id_raw = item.get("check_id") if isinstance(item, dict) else None
            rejected.append({"index": index, "check_id": check_id_raw, "error": str(exc)})
            continue
        update = record_check_outcome(monitor_id, check_id, outcome, checked_at=checked_at, agent=agent)
        if update.duplicate:
            duplicates += 1
            continue
        accepted += 1
        if update.notification_event_id:
            _queue_notification(update.notification_event_id)

    if rejected:
        logger.warning("agent results rejected agent_id=%s rejected=%s first_error=%s", agent.pk, len(rejected), rejected[0]["error"])
    return JsonResponse({"accepted": accepted, "duplicates": duplicates, "rejected": rejected})
