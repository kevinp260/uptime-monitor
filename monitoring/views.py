import uuid
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Case, Count, IntegerField, Q, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from monitoring.forms import MonitorForm
from monitoring.models import Incident, Monitor
from monitoring.tasks import check_monitor


def healthz(request):
    return JsonResponse({"status": "ok"})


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


@login_required
def dashboard(request):
    since = timezone.now() - timedelta(hours=24)
    monitors = list(
        Monitor.objects.annotate(
            checks_24h=Count("checks", filter=Q(checks__checked_at__gte=since)),
            successes_24h=Count("checks", filter=Q(checks__checked_at__gte=since, checks__success=True)),
            state_order=Case(
                When(enabled=True, current_state=Monitor.State.DOWN, then=0),
                When(enabled=True, current_state=Monitor.State.UNKNOWN, then=1),
                When(enabled=True, current_state=Monitor.State.UP, then=2),
                default=3,
                output_field=IntegerField(),
            ),
        ).order_by("state_order", "name")
    )
    for monitor in monitors:
        monitor.uptime_24h = (
            round((monitor.successes_24h / monitor.checks_24h) * 100, 2) if monitor.checks_24h else None
        )
    return render(
        request,
        "monitoring/dashboard.html",
        {
            "monitors": monitors,
            "down_count": sum(m.enabled and m.current_state == Monitor.State.DOWN for m in monitors),
            "enabled_count": sum(m.enabled for m in monitors),
        },
    )


@login_required
def monitor_detail(request, pk):
    monitor = get_object_or_404(Monitor, pk=pk)
    recent_checks = monitor.checks.all()[:20]
    recent_incidents = monitor.incidents.all()[:10]
    since = timezone.now() - timedelta(days=30)
    aggregate = monitor.checks.filter(checked_at__gte=since).aggregate(
        total=Count("pk"), successful=Count("pk", filter=Q(success=True))
    )
    uptime_30d = round(aggregate["successful"] / aggregate["total"] * 100, 3) if aggregate["total"] else None
    return render(
        request,
        "monitoring/monitor_detail.html",
        {
            "monitor": monitor,
            "recent_checks": recent_checks,
            "recent_incidents": recent_incidents,
            "uptime_30d": uptime_30d,
        },
    )


@login_required
def monitor_create(request):
    form = MonitorForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        monitor = form.save()
        messages.success(request, f"Monitor “{monitor.name}” created and scheduled.")
        return redirect("monitoring:monitor_detail", pk=monitor.pk)
    return render(request, "monitoring/monitor_form.html", {"form": form, "title": "Add monitor"})


@login_required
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
        {"form": form, "monitor": monitor, "title": f"Edit {monitor.name}"},
    )


@login_required
def monitor_delete(request, pk):
    monitor = get_object_or_404(Monitor, pk=pk)
    if request.method == "POST":
        name = monitor.name
        monitor.delete()
        messages.success(request, f"Monitor “{name}” and its history were permanently deleted.")
        return redirect("monitoring:dashboard")
    return render(request, "monitoring/monitor_confirm_delete.html", {"monitor": monitor})


@login_required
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
    messages.success(request, f"Monitor “{monitor.name}” {'enabled' if monitor.enabled else 'disabled'}.")
    return redirect(request.POST.get("next") or reverse("monitoring:monitor_detail", args=[monitor.pk]))


@login_required
@require_POST
def monitor_check_now(request, pk):
    monitor = get_object_or_404(Monitor, pk=pk)
    if not monitor.enabled:
        messages.error(request, "Enable this monitor before checking it.")
    else:
        try:
            check_monitor.delay(monitor.pk, str(uuid.uuid4()))
        except Exception:
            messages.error(request, "The check could not be queued. Verify that Redis is available.")
        else:
            messages.success(request, "Check queued. Refresh shortly to see the result.")
    return redirect("monitoring:monitor_detail", pk=monitor.pk)


@login_required
def check_history(request, pk):
    monitor = get_object_or_404(Monitor, pk=pk)
    paginator = Paginator(monitor.checks.all(), 50)
    return render(
        request,
        "monitoring/check_history.html",
        {"monitor": monitor, "page_obj": paginator.get_page(request.GET.get("page"))},
    )


@login_required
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
