"""Move every registered push device to kvn-notify, so nobody has to turn
notifications on again. The VAPID keys stay the same, which keeps the devices valid."""

import hashlib

from django.db import migrations


def copy_devices(apps, schema_editor):
    OldSubscription = apps.get_model("monitoring", "PushSubscription")
    NewSubscription = apps.get_model("kvn_notify", "PushSubscription")
    for old in OldSubscription.objects.all().iterator():
        NewSubscription.objects.update_or_create(
            # Historical models skip the model's save(), so the hash is set here.
            endpoint_hash=hashlib.sha256(old.endpoint.encode("utf-8")).hexdigest(),
            defaults={
                "user_id": old.owner_id,
                "endpoint": old.endpoint,
                "p256dh": old.p256dh,
                "auth": old.auth,
                "user_agent": (old.user_agent or old.device_label)[:512],
                "active": old.active,
                "disabled_at": old.disabled_at,
                "disabled_reason": "" if old.active else "Disabled before moving to kvn-notify",
            },
        )


def copy_devices_back(apps, schema_editor):
    OldSubscription = apps.get_model("monitoring", "PushSubscription")
    NewSubscription = apps.get_model("kvn_notify", "PushSubscription")
    for new in NewSubscription.objects.all().iterator():
        OldSubscription.objects.update_or_create(
            endpoint=new.endpoint,
            defaults={
                "owner_id": new.user_id,
                "p256dh": new.p256dh,
                "auth": new.auth,
                "user_agent": new.user_agent[:500],
                "active": new.active,
                "disabled_at": new.disabled_at,
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ("monitoring", "0007_incident_monitoring_stopped"),
        ("kvn_notify", "0001_initial"),
    ]

    operations = [migrations.RunPython(copy_devices, copy_devices_back)]
