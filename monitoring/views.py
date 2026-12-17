import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, IntegerField, Q, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from django.views.decorators.http import require_POST, require_safe
from django_otp.decorators import otp_required

from monitoring.forms import MonitorForm
from kvn_notify.models import PushSubscription
from monitoring.models import Agent, CheckResult, Incident, LocationStatus, Monitor, MonitorWarning
from monitoring.services import charts, stats
from monitoring.services.health_warnings import close_warnings_quietly
from monitoring.services.state_machine import majority, stop_monitoring
from monitoring.services.widget_status import cached_widget_status
from monitoring.tasks import check_monitor




def healthz(request):
    return JsonResponse({"status": "ok"})


@require_safe
def widget_status(request):
    """Public on purpose, like healthz: only monitors with a widget label, no private data."""
    response = JsonResponse(cached_widget_status())
    response["Cache-Control"] = "no-store"
    return response


def pwa_manifest(request):
    return JsonResponse(
        {
            "id": "/",
            "name": "Uptime Monitor",
            "short_name": "Uptime",
            "description": "Private self-hosted uptime monitoring dashboard.",
            "start_url": reverse("monitoring:dashboard"),
            "scope": "/",
            "display": "standalone",
            "background_color": "#0b0f14",
            "theme_color": "#0b0f14",
            "orientation": "any",
            "icons": [
                {
                    "src": static("icons/uptime-192.png"),
                    "sizes": "192x192",
                    "type": "image/png",
                    "purpose": "any",
                },
                {
                    "src": static("icons/uptime-512.png"),
                    "sizes": "512x512",
                    "type": "image/png",
                    "purpose": "any maskable",
                },
            ],
            "shortcuts": [
                {
                    "name": "Add monitor",
                    "short_name": "Add",
                    "url": reverse("monitoring:monitor_create"),
                },
                {
                    "name": "Incident history",
                    "short_name": "Incidents",
                    "url": reverse("monitoring:incident_history"),
                },
            ],
        },
        content_type="application/manifest+json",
    )


def service_worker(request):
    response = render(request, "monitoring/service-worker.js", content_type="application/javascript")
    response["Service-Worker-Allowed"] = "/"
    response["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


def pwa_offline(request):
    return render(request, "monitoring/offline.html")


def _open_warnings_by_monitor(monitor_ids=None):
    warnings = MonitorWarning.objects.filter(resolved_at__isnull=True).order_by("kind")
    if monitor_ids is not None:
        warnings = warnings.filter(monitor_id__in=monitor_ids)
    grouped = {}
    for warning in warnings:
        grouped.setdefault(warning.monitor_id, []).append(warning)
    return grouped


def _partial_failures(monitors):
    """Locations that currently see a monitor DOWN while the monitor as a whole is not."""
    by_id = {m.pk: m for m in monitors if m.enabled and m.current_state != Monitor.State.DOWN}
    result = {}
    now = timezone.now()
    statuses = LocationStatus.objects.filter(monitor_id__in=by_id, state=Monitor.State.DOWN).select_related("agent")
    for status in statuses:
        monitor = by_id[status.monitor_id]
        if (status.agent_id is None or status.agent.enabled) and status.is_fresh(now, monitor):
            result.setdefault(monitor.pk, []).append(status.location_name)
    return {pk: sorted(names) for pk, names in result.items()}


def _strip_legend():
    return [
        ("ok", "Healthy"),
        ("degraded", "Failed checks"),
        ("bad", "Outage"),
        ("none", "No data"),
    ]


@otp_required
def dashboard(request):
    since = timezone.now() - timedelta(hours=24)
    monitors = list(
        Monitor.objects.annotate(
            checks_24h=Count("checks", filter=Q(checks__checked_at__gte=since, checks__agent__isnull=True)),
            successes_24h=Count(
                "checks",
                filter=Q(checks__checked_at__gte=since, checks__success=True, checks__agent__isnull=True),
            ),
            state_order=Case(
                When(enabled=True, current_state=Monitor.State.DOWN, then=0),
                When(enabled=True, current_state=Monitor.State.UNKNOWN, then=1),
                When(enabled=True, current_state=Monitor.State.UP, then=2),
                default=3,
                output_field=IntegerField(),
            ),
        ).order_by("state_order", "name")
    )
    hourly = stats.hourly_buckets([m.pk for m in monitors])
    warnings = _open_warnings_by_monitor([m.pk for m in monitors])
    failing_from = _partial_failures(monitors)
    for monitor in monitors:
        monitor.uptime_24h = (
            round((monitor.successes_24h / monitor.checks_24h) * 100, 2) if monitor.checks_24h else None
        )
        monitor.uptime_level = stats.uptime_level(monitor.successes_24h, monitor.checks_24h)
        buckets = hourly.get(monitor.pk, [])
        monitor.hourly_strip = charts.hourly_strip(buckets)
        monitor.sparkline = charts.sparkline([b.avg_ms for b in buckets])
        monitor.open_warnings = warnings.get(monitor.pk, [])
        monitor.failing_from = failing_from.get(monitor.pk, [])

    enabled = [m for m in monitors if m.enabled]
    totals = sum(m.checks_24h for m in enabled)
    successes = sum(m.successes_24h for m in enabled)
    return render(
        request,
        "monitoring/dashboard.html",
        {
            "monitors": monitors,
            "down_count": sum(m.current_state == Monitor.State.DOWN for m in enabled),
            "up_count": sum(m.current_state == Monitor.State.UP for m in enabled),
            "unknown_count": sum(m.current_state == Monitor.State.UNKNOWN for m in enabled),
            "warning_count": sum(len(m.open_warnings) for m in enabled),
            "paused_count": len(monitors) - len(enabled),
            "enabled_count": len(enabled),
            "overall_uptime_24h": stats.uptime_percent(successes, totals),
            "overall_level": stats.uptime_level(successes, totals),
            "strip_legend": _strip_legend(),
        },
    )


@otp_required
def monitor_detail(request, pk):
    monitor = get_object_or_404(Monitor, pk=pk)
    now = timezone.now()
    check_now = _pending_check(request, monitor, now=now)
    if check_now:
        finished = _pending_check_result(monitor, check_now)
        if finished:
            # Done before the page loaded: say so instead of showing progress.
            _forget_pending_check(request, monitor)
            messages.success(request, f"Checked just now: {_summarize_check(finished)}.")
            check_now = None
        else:
            check_now["elapsed_seconds"] = max(0, round((now - check_now["queued_at"]).total_seconds()))
    recent_checks = monitor.checks.select_related("agent")[:20]
    recent_incidents = monitor.incidents.all()[:10]
    range_key = request.GET.get("range", stats.DEFAULT_RANGE)
    if range_key not in stats.RANGES:
        range_key = stats.DEFAULT_RANGE
    series = stats.latency_series(monitor, range_key, now=now)
    threshold = stats.slow_threshold_for(monitor)
    scale = stats.gauge_scale(monitor)
    days = stats.daily_uptime(monitor, now=now)
    periods = stats.uptime_periods(monitor, now=now)
    has_agents = Agent.objects.exists()
    locations = stats.location_rows(monitor, now=now) if has_agents else []
    voting = sum(1 for row in locations if row.voting)
    tls_days_left = None
    if monitor.tls_expires_at:
        tls_days_left = max(0, int((monitor.tls_expires_at - now).total_seconds() // 86400))
    return render(
        request,
        "monitoring/monitor_detail.html",
        {
            "monitor": monitor,
            "check_now": check_now,
            "recent_checks": recent_checks,
            "recent_incidents": recent_incidents,
            "uptime_30d": periods[-1]["uptime"],
            "uptime_periods": periods,
            "daily_strip": charts.daily_strip(days),
            "days_with_data": sum(1 for d in days if d.total),
            "gauge": charts.gauge(scale),
            "gauge_scale": scale,
            "series": series,
            "latency_chart_wide": charts.latency_chart(series, threshold_ms=threshold),
            "latency_chart_compact": charts.latency_chart(
                series, threshold_ms=threshold, width=380, height=230, compact=True
            ),
            "has_failures": series.failures > 0,
            "has_outages": bool(series.outages),
            "show_threshold": threshold is not None,
            "slow_threshold": threshold,
            "slow_threshold_is_custom": bool(monitor.slow_threshold_ms),
            "baseline_min_samples": stats.BASELINE_MIN_SAMPLES,
            "ranges": [(key, value["label"]) for key, value in stats.RANGES.items()],
            "range_key": series.range_key,
            "open_warnings": monitor.health_warnings.filter(resolved_at__isnull=True),
            "recent_warnings": monitor.health_warnings.all()[:5],
            "tls_days_left": tls_days_left,
            "ssl_warning_days": settings.SSL_EXPIRY_WARNING_DAYS,
            "strip_legend": _strip_legend(),
            "has_agents": has_agents,
            "locations": locations,
            "voting_count": voting,
            "majority_needed": majority(voting) if voting else 1,
            "primary_name": settings.PRIMARY_LOCATION_NAME,
        },
    )


def _form_context():
    return {"content_max_kb": settings.CONTENT_CHECK_MAX_BYTES // 1024}


@otp_required
def monitor_create(request):
    form = MonitorForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        monitor = form.save()
        messages.success(request, f"Monitor “{monitor.name}” created and scheduled.")
        return redirect("monitoring:monitor_detail", pk=monitor.pk)
    return render(request, "monitoring/monitor_form.html", {"form": form, "title": "Add monitor", **_form_context()})


@otp_required
def monitor_edit(request, pk):
    monitor = get_object_or_404(Monitor, pk=pk)
    form = MonitorForm(request.POST or None, instance=monitor)
    if request.method == "POST" and form.is_valid():
        monitor = form.save()
        messages.success(request, f"Monitor “{monitor.name}” updated.")
        return redirect("monitoring:monitor_detail", pk=monitor.pk)
    return render(
        request,
        "monitoring/monitor_form.html",
        {"form": form, "monitor": monitor, "title": f"Edit {monitor.name}", **_form_context()},
    )


@otp_required
def monitor_delete(request, pk):
    monitor = get_object_or_404(Monitor, pk=pk)
    if request.method == "POST":
        name = monitor.name
        monitor.delete()
        messages.success(request, f"Monitor “{name}” and its history were permanently deleted.")
        return redirect("monitoring:dashboard")
    return render(request, "monitoring/monitor_confirm_delete.html", {"monitor": monitor})


@otp_required
@require_POST
def monitor_toggle(request, pk):
    monitor = get_object_or_404(Monitor, pk=pk)
    monitor.enabled = not monitor.enabled
    monitor.next_check_at = timezone.now() if monitor.enabled else None
    if not monitor.enabled:
        monitor.check_lock_until = None
        monitor.check_lock_token = None
    monitor.save(
        update_fields=["enabled", "next_check_at", "check_lock_until", "check_lock_token", "updated_at"]
    )
    message = f"Monitor “{monitor.name}” {'enabled' if monitor.enabled else 'disabled'}."
    if not monitor.enabled:
        close_warnings_quietly(monitor)
        if stop_monitoring(monitor.pk):
            message += " Its open incident was closed as “monitoring stopped”."
    messages.success(request, message)
    return redirect(request.POST.get("next") or reverse("monitoring:monitor_detail", args=[monitor.pk]))


# "Check now" remembers the queued check in the session, per monitor, so the detail
# page can show its progress and reload itself once the result is recorded.
CHECK_NOW_SESSION_KEY = "check_now"
CHECK_NOW_FORGET_AFTER = timedelta(minutes=10)


def _pending_check(request, monitor, *, now=None):
    """The check queued with "Check now" for this monitor, or None."""
    entry = request.session.get(CHECK_NOW_SESSION_KEY, {}).get(str(monitor.pk))
    if not isinstance(entry, dict):
        return None
    try:
        execution_id = uuid.UUID(str(entry.get("execution")))
    except ValueError:
        execution_id = None
    queued_at = parse_datetime(str(entry.get("queued_at", "")))
    if execution_id is None or queued_at is None or (now or timezone.now()) - queued_at > CHECK_NOW_FORGET_AFTER:
        _forget_pending_check(request, monitor)
        return None
    return {"execution_id": execution_id, "queued_at": queued_at}


def _forget_pending_check(request, monitor):
    pending = request.session.get(CHECK_NOW_SESSION_KEY)
    if isinstance(pending, dict) and pending.pop(str(monitor.pk), None) is not None:
        request.session.modified = True


def _pending_check_result(monitor, pending):
    # Our own execution, or a check that was already running when the button was
    # pressed (the queued one is then skipped): both are fresh results.
    return (
        CheckResult.objects.filter(monitor=monitor)
        .filter(Q(execution_id=pending["execution_id"]) | Q(agent__isnull=True, checked_at__gte=pending["queued_at"]))
        .order_by("-checked_at", "-pk")
        .first()
    )


def _summarize_check(result):
    parts = ["Up" if result.success else "Down"]
    if result.status_code:
        parts.append(str(result.status_code))
    if not result.success and result.error_type:
        parts.append(result.get_error_type_display())
    if result.response_time_ms is not None:
        parts.append(f"{result.response_time_ms} ms")
    return " · ".join(parts)


@otp_required
@require_POST
def monitor_check_now(request, pk):
    monitor = get_object_or_404(Monitor, pk=pk)
    if not monitor.enabled:
        messages.error(request, "Enable this monitor before checking it.")
        return redirect("monitoring:monitor_detail", pk=monitor.pk)
    execution_id = uuid.uuid4()
    try:
        check_monitor.delay(monitor.pk, str(execution_id))
    except Exception:
        messages.error(request, "The check could not be queued. Verify that Redis is available.")
    else:
        pending = request.session.get(CHECK_NOW_SESSION_KEY)
        if not isinstance(pending, dict):
            pending = {}
        pending[str(monitor.pk)] = {"execution": str(execution_id), "queued_at": timezone.now().isoformat()}
        request.session[CHECK_NOW_SESSION_KEY] = pending
    return redirect("monitoring:monitor_detail", pk=monitor.pk)


@otp_required
def monitor_check_status(request, pk):
    """Polled by check-progress.js while a "Check now" is in flight."""
    monitor = get_object_or_404(Monitor, pk=pk)
    now = timezone.now()
    pending = _pending_check(request, monitor, now=now)
    if pending is None:
        return JsonResponse({"pending": False, "result": None})
    result = _pending_check_result(monitor, pending)
    if result is None:
        running = bool(monitor.check_lock_until and monitor.check_lock_until > now)
        return JsonResponse(
            {
                "pending": True,
                "running": running,
                "elapsed_seconds": round((now - pending["queued_at"]).total_seconds(), 1),
            }
        )
    _forget_pending_check(request, monitor)
    return JsonResponse(
        {
            "pending": False,
            "result": {"success": result.success, "summary": _summarize_check(result)},
        }
    )


@otp_required
def check_history(request, pk):
    monitor = get_object_or_404(Monitor, pk=pk)
    paginator = Paginator(monitor.checks.select_related("agent"), 50)
    return render(
        request,
        "monitoring/check_history.html",
        {
            "monitor": monitor,
            "page_obj": paginator.get_page(request.GET.get("page")),
            "has_agents": Agent.objects.exists(),
            "primary_name": settings.PRIMARY_LOCATION_NAME,
        },
    )


@otp_required
def incident_history(request):
    incidents = Incident.objects.select_related("monitor")
    monitor_id = request.GET.get("monitor")
    status = request.GET.get("status")
    date_from = parse_date(request.GET.get("from", ""))
    date_to = parse_date(request.GET.get("to", ""))
    if monitor_id and monitor_id.isdigit():
        incidents = incidents.filter(monitor_id=monitor_id)
    if status == "open":
        incidents = incidents.filter(resolved_at__isnull=True)
    elif status == "resolved":
        incidents = incidents.filter(resolved_at__isnull=False)
    if date_from:
        incidents = incidents.filter(started_at__date__gte=date_from)
    if date_to:
        incidents = incidents.filter(started_at__date__lte=date_to)
    paginator = Paginator(incidents, 50)
    return render(
        request,
        "monitoring/incident_history.html",
        {
            "page_obj": paginator.get_page(request.GET.get("page")),
            "monitors": Monitor.objects.order_by("name"),
            "selected_monitor": monitor_id or "",
            "selected_status": status or "",
        },
    )


@otp_required
def notification_settings(request):
    return render(
        request,
        "monitoring/notification_settings.html",
        {
            "subscriptions": PushSubscription.objects.filter(user=request.user).order_by("-active", "-updated_at"),
            "web_push_enabled": settings.WEB_PUSH_ENABLED,
        },
    )


AGENT_TOKEN_SESSION_KEY = "agent_token_once"
AGENT_NAME_MAX = Agent._meta.get_field("name").max_length


def _flash_token(request, agent, token):
    # Shown once on the next page load, then discarded; only the hash is stored.
    request.session[AGENT_TOKEN_SESSION_KEY] = {"agent_id": agent.pk, "token": token}


@otp_required
def agent_list(request):
    error = ""
    name = ""
    if request.method == "POST":
        name = " ".join(request.POST.get("name", "").split())
        if not name:
            error = "Enter a name for the location, e.g. Frankfurt VPS."
        elif len(name) > AGENT_NAME_MAX:
            error = f"Use at most {AGENT_NAME_MAX} characters."
        elif name.casefold() == settings.PRIMARY_LOCATION_NAME.casefold():
            error = "That name is used for the built-in checker."
        elif Agent.objects.filter(name__iexact=name).exists():
            error = "An agent with this name already exists."
        else:
            agent = Agent(name=name)
            token = agent.set_new_token()
            try:
                with transaction.atomic():
                    agent.save()
            except IntegrityError:
                error = "An agent with this name already exists."
            else:
                _flash_token(request, agent, token)
                return redirect("monitoring:agent_list")

    new_token = request.session.pop(AGENT_TOKEN_SESSION_KEY, None)
    new_agent = Agent.objects.filter(pk=new_token["agent_id"]).first() if new_token else None
    agents = list(Agent.objects.all())
    return render(
        request,
        "monitoring/agents.html",
        {
            "agents": agents,
            "online_count": sum(a.status == "online" for a in agents),
            "new_agent": new_agent,
            "new_token": new_token["token"] if new_agent else "",
            "server_url": request.build_absolute_uri("/").rstrip("/"),
            "primary_name": settings.PRIMARY_LOCATION_NAME,
            "form_error": error,
            "form_name": name,
            "name_max": AGENT_NAME_MAX,
        },
    )


@otp_required
@require_POST
def agent_toggle(request, pk):
    agent = get_object_or_404(Agent, pk=pk)
    agent.enabled = not agent.enabled
    agent.save(update_fields=["enabled"])
    state = "enabled" if agent.enabled else "disabled: its token is rejected and it no longer votes"
    messages.success(request, f"Agent “{agent.name}” {state}.")
    return redirect("monitoring:agent_list")


@otp_required
@require_POST
def agent_rotate(request, pk):
    agent = get_object_or_404(Agent, pk=pk)
    token = agent.set_new_token()
    agent.save(update_fields=["token_hash", "token_hint"])
    _flash_token(request, agent, token)
    messages.success(request, f"New token issued for “{agent.name}”. The old token stopped working immediately.")
    return redirect("monitoring:agent_list")


@otp_required
def agent_delete(request, pk):
    agent = get_object_or_404(Agent, pk=pk)
    if request.method == "POST":
        name = agent.name
        agent.delete()
        messages.success(request, f"Agent “{name}” and its check history were deleted.")
        return redirect("monitoring:agent_list")
    return render(
        request,
        "monitoring/agent_confirm_delete.html",
        {"agent": agent, "check_count": agent.checks.count()},
    )
