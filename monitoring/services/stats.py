"""Read-only aggregations of check history for charts, gauges and alert baselines.

Everything here is check-based (successful checks / total checks), like the rest of
the app, and is computed from ``CheckResult`` rows inside the retention window.
Charts, uptime and baselines use the built-in checker only (``agent IS NULL``), so
response times from different locations are never mixed; agents get their own
per-location figures (see ``location_rows``).
"""

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta

from django.conf import settings
from django.db.models import Avg, Count, Q
from django.db.models.functions import TruncDate, TruncHour
from django.utils import timezone

from monitoring.models import CheckResult


BASELINE_DAYS = 7
BASELINE_MIN_SAMPLES = 30
# The most recent hour is left out of the baseline so a slowdown that is happening
# right now does not raise the bar it is being measured against.
BASELINE_EXCLUDE_RECENT = timedelta(hours=1)

UPTIME_OK = 99.5
UPTIME_DEGRADED = 95.0


def percentile(sorted_values, q):
    """Linear-interpolated percentile of an already sorted list (q in 0..100)."""
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (len(sorted_values) - 1) * (q / 100)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return sorted_values[low]
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (rank - low)


def uptime_level(successes, total):
    """Classify a bucket for the status strips: none / ok / degraded / bad."""
    if not total:
        return "none"
    ratio = successes / total * 100
    if ratio >= UPTIME_OK:
        return "ok"
    if ratio >= UPTIME_DEGRADED:
        return "degraded"
    return "bad"


def strip_level(successes, total, outage=False):
    """Status-strip cell: "bad" means a confirmed outage (incident) touched the bucket,
    "degraded" means failed checks that never became an outage, "ok" otherwise."""
    if outage:
        return "bad"
    if not total:
        return "none"
    return "ok" if successes / total * 100 >= UPTIME_OK else "degraded"


def _incident_spans(monitor_ids, start, end):
    from monitoring.models import Incident

    spans = {}
    rows = Incident.objects.filter(monitor_id__in=monitor_ids, started_at__lt=end).filter(
        Q(resolved_at__isnull=True) | Q(resolved_at__gt=start)
    )
    for incident in rows:
        spans.setdefault(incident.monitor_id, []).append((incident.started_at, incident.resolved_at or end))
    return spans


def _overlaps(spans, start, end):
    return any(s < end and e > start for s, e in spans)


def uptime_percent(successes, total, digits=2):
    return round(successes / total * 100, digits) if total else None


# --------------------------------------------------------------------------- baseline


@dataclass(frozen=True)
class Baseline:
    p50_ms: int | None
    p95_ms: int | None
    samples: int


def compute_latency_baseline(monitor_id, *, now=None, since=None):
    """Median and p95 of healthy built-in checks over 7 days (and after ``since``)."""
    now = now or timezone.now()
    start = now - timedelta(days=BASELINE_DAYS)
    if since and since > start:
        start = since
    values = sorted(
        CheckResult.objects.filter(
            monitor_id=monitor_id,
            agent__isnull=True,
            success=True,
            response_time_ms__isnull=False,
            checked_at__gte=start,
            checked_at__lt=now - BASELINE_EXCLUDE_RECENT,
        ).values_list("response_time_ms", flat=True)
    )
    if len(values) < BASELINE_MIN_SAMPLES:
        return Baseline(None, None, len(values))
    return Baseline(round(percentile(values, 50)), round(percentile(values, 95)), len(values))


def automatic_slow_threshold(baseline_p50, baseline_p95):
    if baseline_p50 is None:
        return None
    return max(
        round(baseline_p50 * settings.SLOW_RESPONSE_FACTOR),
        baseline_p95 or 0,
        settings.SLOW_RESPONSE_MIN_MS,
    )


def slow_threshold_for(monitor):
    """The response time (ms) above which this monitor counts as slow, or None if unknown."""
    if monitor.slow_threshold_ms:
        return monitor.slow_threshold_ms
    return automatic_slow_threshold(monitor.latency_baseline_ms, monitor.latency_baseline_p95_ms)


# --------------------------------------------------------------------------- gauge


@dataclass(frozen=True)
class GaugeScale:
    value_ms: int | None
    normal_max: int
    slow_at: int
    scale_max: int
    has_baseline: bool
    failed: bool = False

    @property
    def zone(self):
        if self.failed:
            return "failed"
        if self.value_ms is None:
            return "none"
        if self.value_ms <= self.normal_max:
            return "ok"
        if self.value_ms < self.slow_at:
            return "degraded"
        return "bad"

    @property
    def zone_label(self):
        return {
            "none": "No measurement yet",
            "failed": "Last check failed",
            "ok": "Normal",
            "degraded": "Slower than usual",
            "bad": "Slow",
        }[self.zone]


def _nice_ceiling(value):
    """Round up to 1, 1.5, 2, 2.5, 3, 4, 5, 6, 8 x 10^n for readable scale ends."""
    if value <= 0:
        return 100
    magnitude = 10 ** math.floor(math.log10(value))
    for step in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if value <= step * magnitude:
            return int(step * magnitude)
    return int(10 * magnitude)


def gauge_scale(monitor):
    """Zones for the response-time gauge.

    Green runs up to the monitor's usual slow end (7-day p95), red starts at the slow
    alert threshold, amber is in between. Without enough history, fixed defaults apply.
    """
    has_baseline = monitor.latency_baseline_ms is not None
    slow_at = slow_threshold_for(monitor) or settings.SLOW_RESPONSE_MIN_MS * 3
    baseline_p95 = monitor.latency_baseline_p95_ms
    if has_baseline and baseline_p95 and baseline_p95 < slow_at:
        normal_max = baseline_p95
    else:
        normal_max = max(1, round(slow_at / 2))
    # A fast error page (e.g. an instant 502) is not a "normal" response time.
    failed = bool(monitor.last_checked_at and monitor.last_error)
    value = None if failed else monitor.last_response_time_ms
    scale_max = _nice_ceiling(max(slow_at * 1.5, value or 0))
    return GaugeScale(value, normal_max, slow_at, scale_max, has_baseline, failed)


# --------------------------------------------------------------------------- dashboard


@dataclass
class HourBucket:
    start: object
    total: int = 0
    successes: int = 0
    avg_ms: int | None = None
    outage: bool = False

    @property
    def level(self):
        return strip_level(self.successes, self.total, self.outage)


def hourly_buckets(monitor_ids, *, now=None, hours=24):
    """Per-monitor list of the last ``hours`` clock hours (oldest first), aggregated in SQL."""
    now = now or timezone.now()
    current_hour = now.replace(minute=0, second=0, microsecond=0)
    first_hour = current_hour - timedelta(hours=hours - 1)
    rows = (
        CheckResult.objects.filter(monitor_id__in=monitor_ids, agent__isnull=True, checked_at__gte=first_hour)
        .annotate(hour=TruncHour("checked_at", tzinfo=UTC))
        .values("monitor_id", "hour")
        .annotate(
            total=Count("pk"),
            successes=Count("pk", filter=Q(success=True)),
            avg_ms=Avg("response_time_ms", filter=Q(success=True)),
        )
    )
    starts = [first_hour + timedelta(hours=i) for i in range(hours)]
    result = {mid: [HourBucket(start) for start in starts] for mid in monitor_ids}
    for row in rows:
        hour = row["hour"]
        if hour is None:
            continue
        index = int((hour - first_hour).total_seconds() // 3600)
        if 0 <= index < hours and row["monitor_id"] in result:
            bucket = result[row["monitor_id"]][index]
            bucket.total = row["total"]
            bucket.successes = row["successes"]
            bucket.avg_ms = round(row["avg_ms"]) if row["avg_ms"] is not None else None
    spans = _incident_spans(monitor_ids, first_hour, now)
    for monitor_id, monitor_spans in spans.items():
        for bucket in result.get(monitor_id, []):
            bucket.outage = _overlaps(monitor_spans, bucket.start, bucket.start + timedelta(hours=1))
    return result


# --------------------------------------------------------------------------- detail page


RANGES = {
    "24h": {"label": "24 hours", "window": timedelta(hours=24), "bucket": timedelta(minutes=30)},
    "7d": {"label": "7 days", "window": timedelta(days=7), "bucket": timedelta(hours=2)},
    "30d": {"label": "30 days", "window": timedelta(days=30), "bucket": timedelta(hours=8)},
}
DEFAULT_RANGE = "24h"


@dataclass
class LatencyBucket:
    start: object
    end: object
    total: int = 0
    failures: int = 0
    p50_ms: int | None = None
    p95_ms: int | None = None
    _times: list = field(default_factory=list, repr=False)


@dataclass
class LatencySeries:
    range_key: str
    start: object
    end: object
    buckets: list
    outages: list  # (start, end) pairs clipped to the window
    p50_ms: int | None
    p95_ms: int | None
    checks: int
    failures: int


def latency_series(monitor, range_key=DEFAULT_RANGE, *, now=None):
    config = RANGES.get(range_key) or RANGES[DEFAULT_RANGE]
    range_key = range_key if range_key in RANGES else DEFAULT_RANGE
    now = now or timezone.now()
    bucket_size = config["bucket"]
    count = int(config["window"] / bucket_size)
    # Align bucket edges to the bucket size so charts don't shift on every refresh.
    epoch_seconds = int(now.timestamp())
    step = int(bucket_size.total_seconds())
    end = now + timedelta(seconds=step - epoch_seconds % step) if epoch_seconds % step else now
    start = end - bucket_size * count
    buckets = [LatencyBucket(start + bucket_size * i, start + bucket_size * (i + 1)) for i in range(count)]

    all_times = []
    rows = monitor.checks.filter(agent__isnull=True, checked_at__gte=start, checked_at__lt=end).values_list(
        "checked_at", "success", "response_time_ms"
    )
    for checked_at, success, response_ms in rows.iterator(chunk_size=5000):
        index = int((checked_at - start) / bucket_size)
        if not 0 <= index < count:
            continue
        bucket = buckets[index]
        bucket.total += 1
        if not success:
            bucket.failures += 1
        elif response_ms is not None:
            bucket._times.append(response_ms)
            all_times.append(response_ms)

    for bucket in buckets:
        if bucket._times:
            bucket._times.sort()
            bucket.p50_ms = round(percentile(bucket._times, 50))
            bucket.p95_ms = round(percentile(bucket._times, 95))
        bucket._times = []

    outages = []
    for incident in monitor.incidents.filter(started_at__lt=end).filter(
        Q(resolved_at__isnull=True) | Q(resolved_at__gt=start)
    ):
        outages.append((max(incident.started_at, start), min(incident.resolved_at or now, end)))

    all_times.sort()
    return LatencySeries(
        range_key=range_key,
        start=start,
        end=end,
        buckets=buckets,
        outages=outages,
        p50_ms=round(percentile(all_times, 50)) if all_times else None,
        p95_ms=round(percentile(all_times, 95)) if all_times else None,
        checks=sum(b.total for b in buckets),
        failures=sum(b.failures for b in buckets),
    )


@dataclass
class DayBucket:
    day: object
    total: int = 0
    successes: int = 0
    outage: bool = False

    @property
    def level(self):
        return strip_level(self.successes, self.total, self.outage)

    @property
    def uptime(self):
        return uptime_percent(self.successes, self.total)


def daily_uptime(monitor, *, days=90, now=None):
    now = timezone.localtime(now or timezone.now())
    today = now.date()
    first_day = today - timedelta(days=days - 1)
    tz = timezone.get_current_timezone()
    rows = (
        monitor.checks.filter(agent__isnull=True, checked_at__gte=now - timedelta(days=days + 1))
        .annotate(day=TruncDate("checked_at", tzinfo=tz))
        .values("day")
        .annotate(total=Count("pk"), successes=Count("pk", filter=Q(success=True)))
    )
    by_day = {row["day"]: row for row in rows}
    day_start = timezone.make_aware(datetime.combine(first_day, time.min), tz)
    spans = _incident_spans([monitor.pk], day_start, now).get(monitor.pk, [])
    result = []
    for i in range(days):
        day = first_day + timedelta(days=i)
        row = by_day.get(day)
        bucket = DayBucket(day, row["total"], row["successes"]) if row else DayBucket(day)
        start = timezone.make_aware(datetime.combine(day, time.min), tz)
        end = timezone.make_aware(datetime.combine(day + timedelta(days=1), time.min), tz)
        bucket.outage = _overlaps(spans, start, end)
        result.append(bucket)
    return result


def uptime_periods(monitor, *, now=None):
    now = now or timezone.now()
    periods = {"24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30)}
    aggregates = {}
    for key, delta in periods.items():
        since = now - delta
        aggregates[f"{key}_total"] = Count("pk", filter=Q(checked_at__gte=since))
        aggregates[f"{key}_ok"] = Count("pk", filter=Q(checked_at__gte=since, success=True))
    data = monitor.checks.filter(agent__isnull=True, checked_at__gte=now - periods["30d"]).aggregate(**aggregates)
    return [
        {
            "key": key,
            "label": {"24h": "24 hours", "7d": "7 days", "30d": "30 days"}[key],
            "uptime": uptime_percent(data[f"{key}_ok"], data[f"{key}_total"], 3),
            "level": uptime_level(data[f"{key}_ok"], data[f"{key}_total"]),
            "checks": data[f"{key}_total"],
            "failures": data[f"{key}_total"] - data[f"{key}_ok"],
        }
        for key in periods
    ]


# --------------------------------------------------------------------------- locations


@dataclass
class LocationRow:
    status: object
    name: str
    is_primary: bool
    fresh: bool
    voting: bool
    checks_24h: int = 0
    successes_24h: int = 0

    @property
    def uptime_24h(self):
        return uptime_percent(self.successes_24h, self.checks_24h)

    @property
    def uptime_level(self):
        return uptime_level(self.successes_24h, self.checks_24h)

    @property
    def tls_days_left(self):
        expires = self.status.tls_expires_at
        if not expires:
            return None
        return max(0, int((expires - timezone.now()).total_seconds() // 86400))


def location_rows(monitor, *, now=None):
    """One row per location that has checked this monitor: built-in checker first."""
    from monitoring.models import LocationStatus

    now = now or timezone.now()
    statuses = list(LocationStatus.objects.select_related("agent").filter(monitor=monitor))
    counts = {
        row["agent_id"]: row
        for row in monitor.checks.filter(checked_at__gte=now - timedelta(hours=24))
        .values("agent_id")
        .annotate(total=Count("pk"), successes=Count("pk", filter=Q(success=True)))
    }
    rows = []
    for status in statuses:
        fresh = status.is_fresh(now, monitor)
        enabled = status.agent_id is None or status.agent.enabled
        count = counts.get(status.agent_id, {})
        rows.append(
            LocationRow(
                status=status,
                name=status.location_name,
                is_primary=status.agent_id is None,
                fresh=fresh,
                voting=fresh and enabled,
                checks_24h=count.get("total", 0),
                successes_24h=count.get("successes", 0),
            )
        )
    rows.sort(key=lambda row: (not row.is_primary, row.name.lower()))
    return rows
