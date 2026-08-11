from django.utils import timezone

from monitoring.models import Monitor


def create_monitor(**overrides):
    values = {
        "name": "Example",
        "url": "https://example.com/healthz",
        "enabled": True,
        "next_check_at": timezone.now(),
    }
    values.update(overrides)
    return Monitor.objects.create(**values)
