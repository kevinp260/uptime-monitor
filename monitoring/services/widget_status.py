"""What the phone widget shows, served publicly at GET /api/widget-status.

A widget can't sign in or hold a secret, so this data is readable by anyone who finds
the address. Every field is therefore listed here by hand: a monitor appears only if
it has a ``widget_label``, and its URL, real name, status codes, error texts, hosts
and locations never leave the app. Think twice before adding a field.
See docs/decisions/0001-public-widget-status.md.
"""

from django.core.cache import cache
from django.db.models import OuterRef, Subquery
from django.utils import timezone

from monitoring.models import Incident, Monitor, stale_after
from monitoring.services.stats import hourly_buckets, uptime_percent


SCHEMA_VERSION = 1
CACHE_KEY = f"widget-status:v{SCHEMA_VERSION}"
CACHE_SECONDS = 30

_ORDER = {"DOWN": 0, "UNKNOWN": 1, "UP": 2, "PAUSED": 3}


def _iso(value):
    return value.isoformat(timespec="seconds") if value else None


def _monitor_row(monitor, buckets, now):
    state = monitor.current_state if monitor.enabled else "PAUSED"
    checks = sum(bucket.total for bucket in buckets)
    successes = sum(bucket.successes for bucket in buckets)
    expires = monitor.tls_expires_at
    return {
        "label": monitor.widget_label,
        "state": state,
        # The state is old news: checks stopped running (worker or scheduler down).
        "stale": bool(
            monitor.enabled and monitor.last_checked_at and now - monitor.last_checked_at > stale_after(monitor)
        ),
        "down_since": _iso(monitor.open_since) if state == "DOWN" else None,
        "last_outage_at": _iso(monitor.last_outage_at),
        # A fast error page is not a response time worth showing (same rule as the gauge).
        "response_ms": None if monitor.last_error else monitor.last_response_time_ms,
        "uptime_24h": uptime_percent(successes, checks),
        "ssl_days": max(0, (expires - now).days) if expires else None,
        # Average response time per clock hour, oldest first; null = no healthy check.
        "hourly_ms": [bucket.avg_ms for bucket in buckets],
    }


def build_widget_status(*, now=None):
    now = now or timezone.now()
    incidents = Incident.objects.filter(monitor=OuterRef("pk")).order_by("-started_at")
    monitors = list(
        Monitor.objects.exclude(widget_label="").annotate(
            last_outage_at=Subquery(incidents.values("started_at")[:1]),
            open_since=Subquery(incidents.filter(resolved_at__isnull=True).values("started_at")[:1]),
        )
    )
    hourly = hourly_buckets([monitor.pk for monitor in monitors], now=now)
    rows = [_monitor_row(monitor, hourly[monitor.pk], now) for monitor in monitors]
    rows.sort(key=lambda row: (_ORDER[row["state"]], row["label"].lower()))
    return {"schema_version": SCHEMA_VERSION, "generated_at": _iso(now), "monitors": rows}


def cached_widget_status():
    """At most one computation per CACHE_SECONDS, however often the address is requested."""
    data = cache.get(CACHE_KEY)
    if data is None:
        data = build_widget_status()
        cache.set(CACHE_KEY, data, CACHE_SECONDS)
    return data
