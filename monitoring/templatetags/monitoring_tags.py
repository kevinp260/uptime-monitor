from django import template
from django.utils import timezone
from django.utils.timesince import timesince


register = template.Library()


@register.filter
def duration(value):
    if value is None:
        return "—"
    seconds = max(0, int(value.total_seconds()))
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if not parts:
        parts.append(f"{seconds}s")
    return " ".join(parts)


@register.filter
def ago(value):
    """Compact relative time with one unit: "just now", "5 minutes ago", "10 hours ago"."""
    if not value:
        return "Never"
    if (timezone.now() - value).total_seconds() < 60:
        return "just now"
    return f"{timesince(value, depth=1)} ago"
