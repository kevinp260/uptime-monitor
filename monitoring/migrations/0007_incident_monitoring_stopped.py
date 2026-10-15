from django.db import migrations, models
from django.db.models import Max
from django.utils import timezone


def close_incidents_of_disabled_monitors(apps, schema_editor):
    """Apply the new "turning a monitor off closes its incident" rule to existing data.

    Each open incident of a disabled monitor is closed at that monitor's last check
    (when monitoring effectively stopped), marked monitoring_stopped, and the monitor
    and its locations return to UNKNOWN so turning it back on starts cleanly.
    """
    Incident = apps.get_model("monitoring", "Incident")
    Monitor = apps.get_model("monitoring", "Monitor")
    CheckResult = apps.get_model("monitoring", "CheckResult")
    LocationStatus = apps.get_model("monitoring", "LocationStatus")
    NotificationEvent = apps.get_model("monitoring", "NotificationEvent")

    now = timezone.now()
    for incident in Incident.objects.filter(resolved_at__isnull=True, monitor__enabled=False):
        last_check = CheckResult.objects.filter(monitor_id=incident.monitor_id).aggregate(at=Max("checked_at"))["at"]
        incident.resolved_at = max(last_check or now, incident.started_at)
        incident.monitoring_stopped = True
        incident.save(update_fields=["resolved_at", "monitoring_stopped"])
        NotificationEvent.objects.filter(
            incident_id=incident.pk, event_type="DOWN", status__in=["PENDING", "FAILED"]
        ).update(status="CANCELLED", claimed_until=None)

    disabled = Monitor.objects.filter(enabled=False)
    LocationStatus.objects.filter(monitor__in=disabled).update(
        state="UNKNOWN", consecutive_failures=0, consecutive_successes=0, failure_streak_started_at=None
    )
    disabled.update(current_state="UNKNOWN", consecutive_failures=0, consecutive_successes=0, failure_streak_started_at=None)


class Migration(migrations.Migration):

    dependencies = [
        ("monitoring", "0006_review_fixes"),
    ]

    operations = [
        migrations.AddField(
            model_name="incident",
            name="monitoring_stopped",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(close_incidents_of_disabled_monitors, migrations.RunPython.noop),
    ]
