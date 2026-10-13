"""Server-rendered SVG charts.

The production Content-Security-Policy only allows same-origin scripts and styles and
forbids inline ``style`` attributes, so charts are plain SVG markup coloured by CSS
classes (static/charts.css). Hover details use native ``<title>`` tooltips, which need
no JavaScript. Status is never colour-only: problem cells are taller than healthy
ones, "degraded" cells are hatched, and every mark carries a text tooltip.
"""

import math
from datetime import datetime, timedelta

from django.utils import timezone
from django.utils.html import escape
from django.utils.safestring import mark_safe

from .stats import uptime_percent


def _n(value):
    """Compact number formatting for SVG coordinates."""
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _title(text):
    return f"<title>{escape(text)}</title>"


def _local(value):
    return timezone.localtime(value)


def _ms(value):
    if value is None:
        return "—"
    return f"{value / 1000:.2f} s" if value >= 10000 else f"{value:,} ms"


def _checks_text(total, successes):
    if not total:
        return "No checks"
    failed = total - successes
    pct = uptime_percent(successes, total)
    return f"{pct:g}% up · {total} check{'s' if total != 1 else ''}" + (f", {failed} failed" if failed else "")


LEVEL_TEXT = {"ok": "Healthy", "degraded": "Failed checks", "bad": "Outage", "none": "No data"}


# --------------------------------------------------------------------------- status strips


def _strip(cells, *, cell_w, gap, height, label):
    """cells: iterable of (level, tooltip). Healthy cells are shorter so problems stand out."""
    heights = {"ok": height * 0.58, "degraded": height, "bad": height, "none": 4}
    parts = []
    x = 0
    for level, tooltip in cells:
        h = heights[level]
        parts.append(
            f'<g class="strip-cell">{_title(tooltip)}'
            f'<rect class="hit" x="{_n(x)}" y="0" width="{_n(cell_w + gap)}" height="{height}"/>'
            f'<rect class="strip-{level}" x="{_n(x)}" y="{_n(height - h)}" width="{_n(cell_w)}" '
            f'height="{_n(h)}" rx="1.5"/></g>'
        )
        x += cell_w + gap
    width = x - gap
    return mark_safe(
        f'<svg class="status-strip" viewBox="0 0 {_n(width)} {height}" width="{_n(width)}" height="{height}" '
        f'role="img" aria-label="{escape(label)}" preserveAspectRatio="none">{"".join(parts)}</svg>'
    )


def hourly_strip(buckets):
    cells = []
    for bucket in buckets:
        start = _local(bucket.start)
        end = start + timedelta(hours=1)
        tip = f"{start:%b %-d, %H:%M}–{end:%H:%M} · {LEVEL_TEXT[bucket.level]}\n{_checks_text(bucket.total, bucket.successes)}"
        if bucket.avg_ms is not None:
            tip += f"\nAverage response {_ms(bucket.avg_ms)}"
        cells.append((bucket.level, tip))
    outages = sum(b.level == "bad" for b in buckets)
    failures = sum(b.level == "degraded" for b in buckets)
    label = f"Last 24 hours by hour: {outages} with an outage, {failures} with failed checks"
    return _strip(cells, cell_w=7, gap=2, height=26, label=label)


def daily_strip(days):
    cells = []
    for day in days:
        tip = f"{day.day:%a %b %-d, %Y} · {LEVEL_TEXT[day.level]}\n{_checks_text(day.total, day.successes)}"
        cells.append((day.level, tip))
    outages = sum(d.level == "bad" for d in days)
    failures = sum(d.level == "degraded" for d in days)
    label = f"Daily uptime for {len(days)} days: {outages} with an outage, {failures} with failed checks"
    return _strip(cells, cell_w=8, gap=2, height=34, label=label)


# --------------------------------------------------------------------------- sparkline


def sparkline(values, *, width=112, height=30):
    """Single-series trend of hourly average response times; None values leave gaps."""
    points = [(i, v) for i, v in enumerate(values) if v is not None]
    if len(points) < 2:
        return mark_safe(
            f'<svg class="sparkline" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
            f'role="img" aria-label="Not enough response-time data"><line class="spark-empty" x1="0" '
            f'y1="{height - 2}" x2="{width}" y2="{height - 2}"/></svg>'
        )
    low = min(v for _, v in points)
    high = max(v for _, v in points)
    span = max(high - low, max(high * 0.15, 1))
    pad = 4
    step = (width - pad * 2) / max(len(values) - 1, 1)

    def xy(i, v):
        return pad + i * step, height - pad - (v - low) / span * (height - pad * 2)

    segments, current = [], []
    for i, v in enumerate(values):
        if v is None:
            if current:
                segments.append(current)
            current = []
        else:
            current.append(xy(i, v))
    if current:
        segments.append(current)

    paths, areas = [], []
    for seg in segments:
        if len(seg) == 1:
            x, y = seg[0]
            paths.append(f'<circle class="spark-point" cx="{_n(x)}" cy="{_n(y)}" r="1.5"/>')
            continue
        d = "M" + " L".join(f"{_n(x)},{_n(y)}" for x, y in seg)
        paths.append(f'<path class="spark-line" d="{d}"/>')
        areas.append(f'<path class="spark-area" d="{d} L{_n(seg[-1][0])},{height} L{_n(seg[0][0])},{height} Z"/>')
    last_i, last_v = points[-1]
    ex, ey = xy(last_i, last_v)
    label = f"Hourly average response over 24 hours, from {_ms(low)} to {_ms(high)}, latest {_ms(last_v)}"
    return mark_safe(
        f'<svg class="sparkline" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" '
        f'aria-label="{escape(label)}">{_title(label)}{"".join(areas)}{"".join(paths)}'
        f'<circle class="spark-end" cx="{_n(ex)}" cy="{_n(ey)}" r="3"/></svg>'
    )


# --------------------------------------------------------------------------- gauge


def _polar(cx, cy, r, fraction):
    angle = math.pi * (1 - fraction)
    return cx + r * math.cos(angle), cy - r * math.sin(angle)


def _arc(cx, cy, r, f_start, f_end):
    x1, y1 = _polar(cx, cy, r, f_start)
    x2, y2 = _polar(cx, cy, r, f_end)
    return f"M{_n(x1)},{_n(y1)} A{r},{r} 0 0 1 {_n(x2)},{_n(y2)}"


def gauge(scale):
    """Speedometer for the latest response time. Zones: normal, slower than usual, slow."""
    cx, cy, r, stroke = 110, 104, 84, 16
    top = scale.scale_max
    f_normal = min(scale.normal_max / top, 1)
    f_slow = min(scale.slow_at / top, 1)
    gap = 0.012  # surface gap between zone segments

    zones = [("ok", 0, f_normal), ("degraded", f_normal, f_slow), ("bad", f_slow, 1)]
    parts = []
    for level, a, b in zones:
        if b - a > gap * 2:
            parts.append(
                f'<path class="gauge-track gauge-{level}" d="{_arc(cx, cy, r, a + (gap if a else 0), b - (gap if b < 1 else 0))}"/>'
            )

    value = scale.value_ms
    if value is not None:
        f_value = min(value / top, 1)
        if f_value > 0.004:
            parts.append(f'<path class="gauge-fill gauge-{scale.zone}" d="{_arc(cx, cy, r, 0, f_value)}"/>')
        nx, ny = _polar(cx, cy, r - stroke / 2 - 8, f_value)
        parts.append(f'<line class="gauge-needle" x1="{cx}" y1="{cy}" x2="{_n(nx)}" y2="{_n(ny)}"/>')
        parts.append(f'<circle class="gauge-hub" cx="{cx}" cy="{cy}" r="6"/>')
    # Ticks at the zone boundaries, outside the arc.
    for f in (f_normal, f_slow):
        x1, y1 = _polar(cx, cy, r + stroke / 2 + 2, f)
        x2, y2 = _polar(cx, cy, r + stroke / 2 + 7, f)
        parts.append(f'<line class="gauge-tick" x1="{_n(x1)}" y1="{_n(y1)}" x2="{_n(x2)}" y2="{_n(y2)}"/>')
    parts.append(f'<text class="gauge-scale" x="{cx - r}" y="{cy + 18}" text-anchor="middle">0</text>')
    parts.append(f'<text class="gauge-scale" x="{cx + r}" y="{cy + 18}" text-anchor="middle">{escape(_ms(top))}</text>')

    label = (
        f"Latest response {_ms(value)}: {scale.zone_label}. "
        f"Normal up to {_ms(scale.normal_max)}, slow from {_ms(scale.slow_at)}."
    )
    return mark_safe(
        f'<svg class="gauge" viewBox="0 0 220 128" role="img" aria-label="{escape(label)}">'
        f'{_title(label)}{"".join(parts)}</svg>'
    )


# --------------------------------------------------------------------------- latency chart


def _nice_step(raw):
    magnitude = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1
    for step in (1, 2, 2.5, 5, 10):
        if raw <= step * magnitude:
            return step * magnitude
    return 10 * magnitude


def _y_ticks(max_value, count=4):
    step = _nice_step(max(max_value, 1) / count)
    top = step * math.ceil(max(max_value, 1) / step)
    ticks = []
    value = 0
    while value <= top + step / 1000:
        ticks.append(round(value))
        value += step
    return ticks, top


def _tick_label(value):
    if value >= 1000:
        seconds = value / 1000
        return f"{seconds:g} s" if seconds == int(seconds) else f"{seconds:.1f} s"
    return f"{value:g} ms" if value else "0"


def _x_ticks(start, end, range_key, compact):
    """Local-time tick positions aligned to clean boundaries."""
    local_start = _local(start)
    tz = local_start.tzinfo
    if range_key == "24h":
        every = 6 if compact else 4
        cursor = local_start.replace(minute=0, second=0, microsecond=0)
        ticks = []
        while cursor <= _local(end):
            if cursor >= local_start and cursor.hour % every == 0:
                ticks.append((cursor, f"{cursor:%H:%M}"))
            cursor = _local(cursor + timedelta(hours=1))
        return ticks
    every = {"7d": 2 if compact else 1, "30d": 10 if compact else 5}.get(range_key, 1)
    cursor = datetime(local_start.year, local_start.month, local_start.day, tzinfo=tz)
    ticks = []
    index = 0
    while cursor <= _local(end):
        if cursor >= local_start:
            if index % every == 0:
                ticks.append((cursor, f"{cursor:%a %-d}" if range_key == "7d" else f"{cursor:%b %-d}"))
            index += 1
        cursor = timezone.make_aware(datetime(cursor.year, cursor.month, cursor.day) + timedelta(days=1), tz)
    return ticks


def latency_chart(series, *, threshold_ms=None, width=1100, height=260, compact=False):
    left, right, top_pad, bottom = 50, 12, 14, 30
    plot_w = width - left - right
    plot_h = height - top_pad - bottom
    base_y = top_pad + plot_h
    span = (series.end - series.start).total_seconds()
    buckets = series.buckets
    bucket_w = plot_w / len(buckets)

    def x_at(moment):
        return left + (moment - series.start).total_seconds() / span * plot_w

    data_max = max((b.p95_ms or 0) for b in buckets)
    show_threshold = threshold_ms is not None and data_max and threshold_ms <= data_max * 2
    y_max_raw = max(data_max, threshold_ms if show_threshold else 0)
    ticks, y_top = _y_ticks(y_max_raw * 1.08 if y_max_raw else 100)

    def y_at(value):
        return base_y - value / y_top * plot_h

    parts = []
    for tick in ticks:
        y = y_at(tick)
        parts.append(f'<line class="grid" x1="{left}" y1="{_n(y)}" x2="{width - right}" y2="{_n(y)}"/>')
        parts.append(
            f'<text class="axis-label" x="{left - 8}" y="{_n(y + 4)}" text-anchor="end">{escape(_tick_label(tick))}</text>'
        )
    for moment, text in _x_ticks(series.start, series.end, series.range_key, compact):
        x = x_at(moment)
        parts.append(f'<line class="axis-tick" x1="{_n(x)}" y1="{base_y}" x2="{_n(x)}" y2="{base_y + 4}"/>')
        parts.append(f'<text class="axis-label" x="{_n(x)}" y="{base_y + 18}" text-anchor="middle">{escape(text)}</text>')

    for o_start, o_end in series.outages:
        x1, x2 = x_at(o_start), x_at(o_end)
        local_start, local_end = _local(o_start), _local(o_end)
        tip = f"Outage {local_start:%b %-d %H:%M} – {local_end:%b %-d %H:%M}"
        parts.append(
            f'<g>{_title(tip)}<rect class="outage" x="{_n(x1)}" y="{top_pad}" width="{_n(max(x2 - x1, 2))}" '
            f'height="{plot_h}"/></g>'
        )

    # Contiguous runs of buckets that have data; gaps break the line.
    runs, current = [], []
    for i, bucket in enumerate(buckets):
        if bucket.p50_ms is None:
            if current:
                runs.append(current)
            current = []
        else:
            current.append((left + (i + 0.5) * bucket_w, bucket))
    if current:
        runs.append(current)

    for run in runs:
        upper = " L".join(f"{_n(x)},{_n(y_at(b.p95_ms))}" for x, b in run)
        lower = " L".join(f"{_n(x)},{_n(y_at(b.p50_ms))}" for x, b in reversed(run))
        if len(run) > 1:
            parts.append(f'<path class="band" d="M{upper} L{lower} Z"/>')
        line = " L".join(f"{_n(x)},{_n(y_at(b.p50_ms))}" for x, b in run)
        if len(run) > 1:
            parts.append(f'<path class="line" d="M{line}"/>')
        else:
            x, b = run[0]
            parts.append(f'<circle class="line-point" cx="{_n(x)}" cy="{_n(y_at(b.p50_ms))}" r="3"/>')

    if show_threshold:
        y = y_at(threshold_ms)
        parts.append(f'<line class="threshold" x1="{left}" y1="{_n(y)}" x2="{width - right}" y2="{_n(y)}"/>')
        parts.append(
            f'<text class="threshold-label" x="{width - right - 4}" y="{_n(y - 6)}" text-anchor="end">'
            f'Slow alert {escape(_ms(threshold_ms))}</text>'
        )

    # Failed checks: short marks rising from the baseline.
    for i, bucket in enumerate(buckets):
        if bucket.failures:
            w = min(max(bucket_w - 2, 2), 8)
            x = left + (i + 0.5) * bucket_w - w / 2
            parts.append(f'<rect class="failure-mark" x="{_n(x)}" y="{base_y - 7}" width="{_n(w)}" height="7" rx="1"/>')

    parts.append(f'<line class="baseline" x1="{left}" y1="{base_y}" x2="{width - right}" y2="{base_y}"/>')

    # Hover layer: one full-height target per bucket with a guide line and tooltip.
    for i, bucket in enumerate(buckets):
        x0 = left + i * bucket_w
        start, end = _local(bucket.start), _local(bucket.end)
        same_day = start.date() == end.date() or end.hour == 0 and end.minute == 0
        when = f"{start:%a %b %-d, %H:%M}–{end:%H:%M}" if same_day else f"{start:%b %-d %H:%M} – {end:%b %-d %H:%M}"
        if bucket.total:
            tip = f"{when}\nMedian {_ms(bucket.p50_ms)} · 95th percentile {_ms(bucket.p95_ms)}\n"
            tip += _checks_text(bucket.total, bucket.total - bucket.failures)
        else:
            tip = f"{when}\nNo checks"
        cx = x0 + bucket_w / 2
        parts.append(
            f'<g class="hover">{_title(tip)}<rect class="hit" x="{_n(x0)}" y="{top_pad}" width="{_n(bucket_w)}" '
            f'height="{plot_h}"/><line class="guide" x1="{_n(cx)}" y1="{top_pad}" x2="{_n(cx)}" y2="{base_y}"/></g>'
        )

    if not runs:
        parts.append(
            f'<text class="empty-label" x="{left + plot_w / 2}" y="{top_pad + plot_h / 2}" text-anchor="middle">'
            "No successful checks in this period</text>"
        )

    label = (
        f"Response time over {series.range_key}: median {_ms(series.p50_ms)}, 95th percentile "
        f"{_ms(series.p95_ms)}, {series.failures} failed of {series.checks} checks, "
        f"{len(series.outages)} outage{'s' if len(series.outages) != 1 else ''}."
    )
    variant = "compact" if compact else "wide"
    return mark_safe(
        f'<svg class="latency-chart latency-chart-{variant}" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{escape(label)}">{"".join(parts)}</svg>'
    )
