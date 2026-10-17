import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from pywebpush import WebPushException

from kvn_notify.models import Delivery, PushSubscription
from monitoring.services.checker import CheckOutcome
from monitoring.services.state_machine import record_check_outcome
from monitoring.tests.alerting import DOWN, email_alerts, send_queued_alerts
from monitoring.tests.factories import create_monitor, force_otp_login


PUSH_SETTINGS = {
    "WEB_PUSH_ENABLED": True,
    "KVN_NOTIFY": {
        **settings.KVN_NOTIFY,
        "VAPID_PUBLIC_KEY": "public-key",
        "VAPID_PRIVATE_KEY": "private-key",
        "VAPID_SUBJECT": "mailto:owner@example.com",
        # Test endpoints are not real hosts; skip the DNS lookup (IP and scheme checks stay).
        "VALIDATE_PUSH_ENDPOINTS": False,
    },
}

SUBSCRIBE_URL = "/notify/subscriptions/"


class AuthenticationHardeningTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            "admin",
            email="admin@example.com",
            password="test-password",
        )

    def test_django_admin_requires_verified_otp(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("admin:index"))
        self.assertEqual(response.status_code, 302)
        response = self.client.get(reverse("two_factor:profile"))
        self.assertEqual(response.status_code, 302)
        force_otp_login(self.client, self.user)
        response = self.client.get(reverse("admin:index"))
        self.assertEqual(response.status_code, 200)
        response = self.client.get(reverse("two_factor:profile"))
        self.assertEqual(response.status_code, 200)

    def test_first_password_login_to_dashboard_starts_totp_enrollment(self):
        response = self.client.post(
            f"{reverse('two_factor:login')}?next={reverse('monitoring:dashboard')}",
            {
                "monitor_login_view-current_step": "auth",
                "auth-username": self.user.username,
                "auth-password": "test-password",
            },
        )
        self.assertRedirects(response, reverse("two_factor:setup"), fetch_redirect_response=False)

    def test_sessions_use_sliding_ninety_day_expiry_without_otp_remember_cookie(self):
        self.assertEqual(settings.SESSION_COOKIE_AGE, 60 * 60 * 24 * 90)
        self.assertTrue(settings.SESSION_SAVE_EVERY_REQUEST)
        self.assertFalse(settings.SESSION_EXPIRE_AT_BROWSER_CLOSE)
        self.assertFalse(hasattr(settings, "TWO_FACTOR_REMEMBER_COOKIE_AGE"))


@override_settings(**PUSH_SETTINGS)
class PushViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("owner", password="test-password")
        force_otp_login(self.client, self.user)

    def subscription_payload(self):
        return {
            "endpoint": "https://push.example.test/subscription/123",
            "keys": {"p256dh": "Abc_123-xyz", "auth": "Def_456-xyz"},
        }

    def post(self, url, data, client=None):
        return (client or self.client).post(url, data=json.dumps(data), content_type="application/json")

    def test_settings_page_and_key_endpoint_expose_only_the_public_key(self):
        page = self.client.get(reverse("monitoring:notification_settings"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "kvn_notify/kvn-notify.js")
        self.assertNotContains(page, "private-key")
        key = self.client.get("/notify/vapid-key/")
        self.assertEqual(key.json(), {"public_key": "public-key"})

    def test_verified_user_can_register_and_remove_a_device(self):
        response = self.post(SUBSCRIBE_URL, self.subscription_payload())
        self.assertEqual(response.status_code, 201)
        subscription = PushSubscription.objects.get()
        self.assertEqual(subscription.user, self.user)
        self.assertTrue(subscription.active)
        response = self.client.delete(
            SUBSCRIBE_URL, data=json.dumps({"endpoint": subscription.endpoint}), content_type="application/json"
        )
        self.assertEqual(response.status_code, 204)
        self.assertFalse(PushSubscription.objects.exists())

    def test_password_only_session_cannot_register_a_device(self):
        unverified = Client()
        unverified.force_login(self.user)  # logged in, but the second factor was not passed
        response = self.post(SUBSCRIBE_URL, self.subscription_payload(), client=unverified)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.post("/notify/test/", {}, client=unverified).status_code, 403)
        self.assertFalse(PushSubscription.objects.exists())

    def test_anonymous_cannot_register_a_device(self):
        self.assertEqual(self.post(SUBSCRIBE_URL, self.subscription_payload(), client=Client()).status_code, 401)

    def test_private_or_non_https_subscription_is_rejected(self):
        for endpoint in ("http://push.example.test/push", "https://127.0.0.1/push", "https://10.1.2.3/push"):
            payload = {**self.subscription_payload(), "endpoint": endpoint}
            self.assertEqual(self.post(SUBSCRIBE_URL, payload).status_code, 400, endpoint)
        self.assertFalse(PushSubscription.objects.exists())

    def test_test_notification_is_queued_for_the_worker(self):
        self.post(SUBSCRIBE_URL, self.subscription_payload())
        with patch("kvn_notify.tasks.send_deliveries.delay") as delay, self.captureOnCommitCallbacks(execute=True):
            response = self.post("/notify/test/", {})
        self.assertEqual(response.status_code, 202)
        delay.assert_called_once()

    def test_subscription_endpoint_requires_csrf(self):
        csrf_client = Client(enforce_csrf_checks=True)
        force_otp_login(csrf_client, self.user)
        response = self.post(SUBSCRIBE_URL, self.subscription_payload(), client=csrf_client)
        self.assertEqual(response.status_code, 403)


@email_alerts
@override_settings(**PUSH_SETTINGS)
class PushDeliveryTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("owner", password="test-password")
        self.device = PushSubscription.objects.create(
            user=self.user,
            endpoint="https://push.example.test/subscription/secret-id",
            p256dh="Abc_123-xyz",
            auth="Def_456-xyz",
        )

    def go_down(self):
        monitor = create_monitor(current_state="UP", failure_threshold=1)
        record_check_outcome(
            monitor.pk,
            uuid.uuid4(),
            CheckOutcome(False, 502, 100, "HTTP_ERROR", "HTTP 502 Bad Gateway", monitor.url),
        )
        return monitor

    def test_successful_push_does_not_send_email(self):
        self.go_down()
        with patch("pywebpush.webpush") as webpush:
            send_queued_alerts()
        payload = json.loads(webpush.call_args.kwargs["data"])
        self.assertEqual(payload["title"], "[DOWN] Example")
        self.assertEqual(payload["badge"], "/static/icons/uptime-badge-96.png")
        self.assertEqual(payload["tag"].split("-")[0], "incident")
        self.assertEqual(mail.outbox, [])
        self.assertIsNotNone(Delivery.objects.get(notification__type=DOWN).sent_at)

    def test_failed_push_sends_one_email_fallback(self):
        self.go_down()
        gone = WebPushException("gone", response=SimpleNamespace(status_code=410, text=""))
        with patch("pywebpush.webpush", side_effect=gone):
            send_queued_alerts()
            send_queued_alerts()
        self.assertEqual([m.to for m in mail.outbox], [["owner@example.com"]])
        self.assertTrue(mail.outbox[0].subject.startswith("[DOWN] Example"))

    def test_no_device_at_all_sends_the_email_directly(self):
        self.device.delete()
        self.go_down()
        send_queued_alerts()
        self.assertEqual([m.to for m in mail.outbox], [["owner@example.com"]])

    def test_expired_subscription_is_deactivated_without_logging_endpoint(self):
        self.go_down()
        gone = WebPushException("gone", response=SimpleNamespace(status_code=410, text=""))
        with patch("pywebpush.webpush", side_effect=gone), self.assertLogs("kvn_notify", level="WARNING") as captured:
            send_queued_alerts()
        self.device.refresh_from_db()
        self.assertFalse(self.device.active)
        self.assertIsNotNone(self.device.disabled_at)
        self.assertNotIn("secret-id", "\n".join(captured.output))
