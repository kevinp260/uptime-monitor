from django_otp import DEVICE_ID_SESSION_KEY
from django_otp.plugins.otp_totp.models import TOTPDevice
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


def force_otp_login(client, user):
    """Authenticate a test client with a persisted, confirmed OTP device."""

    device = TOTPDevice.objects.create(user=user, name="test authenticator", confirmed=True)
    client.force_login(user)
    session = client.session
    session[DEVICE_ID_SESSION_KEY] = device.persistent_id
    session.save()
    return device
