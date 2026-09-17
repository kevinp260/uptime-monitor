import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.conf import settings
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from pywebpush import WebPushException

from monitoring.models import NotificationEvent, PushSubscription
from monitoring.notifications.webpush import WebPushDeliveryError, WebPushNotificationProvider
from monitoring.services.checker import CheckOutcome
from monitoring.services.state_machine import record_check_outcome
from monitoring.tasks import send_notification_event
from monitoring.tests.factories import create_monitor, force_otp_login


PUSH_SETTINGS = {
    "WEB_PUSH_ENABLED": True,
    "VAPID_PUBLIC_KEY": "public-key",
    "VAPID_PRIVATE_KEY": "private-key",
    "VAPID_SUBJECT": "mailto:owner@example.com",
}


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
            "device_label": "Test phone",
        }

    def test_notification_settings_exposes_only_public_vapid_key(self):
        response = self.client.get(reverse("monitoring:notification_settings"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, PUSH_SETTINGS["VAPID_PUBLIC_KEY"])
        self.assertNotContains(response, PUSH_SETTINGS["VAPID_PRIVATE_KEY"])

    def test_verified_user_can_register_and_disable_subscription(self):
        response = self.client.post(
            reverse("monitoring:push_subscription_create"),
            data=json.dumps(self.subscription_payload()),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201)
        subscription = PushSubscription.objects.get()
        self.assertEqual(subscription.owner, self.user)
        self.assertTrue(subscription.active)
        response = self.client.post(
            reverse("monitoring:push_subscription_delete"),
            data=json.dumps({"endpoint": subscription.endpoint}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        subscription.refresh_from_db()
        self.assertFalse(subscription.active)

    def test_private_or_non_https_subscription_is_rejected(self):
        payload = self.subscription_payload()
        payload["endpoint"] = "http://127.0.0.1/push"
        response = self.client.post(
            reverse("monitoring:push_subscription_create"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(PushSubscription.objects.exists())

    def test_test_notification_is_queued_in_worker(self):
        payload = self.subscription_payload()
        self.client.post(
            reverse("monitoring:push_subscription_create"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        with patch("monitoring.views.send_test_webpush.delay") as delay:
            response = self.client.post(reverse("monitoring:push_notification_test"))
        self.assertEqual(response.status_code, 202)
        delay.assert_called_once_with(self.user.pk)

    def test_subscription_endpoint_requires_csrf(self):
        csrf_client = Client(enforce_csrf_checks=True)
        force_otp_login(csrf_client, self.user)
        response = csrf_client.post(
            reverse("monitoring:push_subscription_create"),
            data=json.dumps(self.subscription_payload()),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)


@override_settings(**PUSH_SETTINGS)
class PushDeliveryTests(TestCase):
    def make_event(self):
        monitor = create_monitor(current_state="UP", failure_threshold=1)
        record_check_outcome(
            monitor.pk,
            uuid.uuid4(),
            CheckOutcome(False, 502, 100, "HTTP_ERROR", "HTTP 502 Bad Gateway", monitor.url),
        )
        return NotificationEvent.objects.get()

    def test_successful_push_is_terminal_and_does_not_queue_email(self):
        event = self.make_event()
        self.assertEqual(event.provider, "webpush")
        with patch(
            "monitoring.tasks.WebPushNotificationProvider.send_down_alert",
            return_value=1,
        ):
            result = send_notification_event.run(event.pk)
        event.refresh_from_db()
        self.assertEqual(result["status"], "sent")
        self.assertEqual(event.status, NotificationEvent.Status.SENT)
        self.assertFalse(NotificationEvent.objects.filter(provider="email").exists())

    def test_failed_push_terminally_queues_one_email_fallback(self):
        event = self.make_event()
        with patch(
            "monitoring.tasks.WebPushNotificationProvider.send_down_alert",
            side_effect=WebPushDeliveryError("No active push subscriptions"),
        ), patch("monitoring.tasks.send_notification_event.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                result = send_notification_event.run(event.pk)
        event.refresh_from_db()
        fallback = NotificationEvent.objects.get(provider="email")
        self.assertEqual(result["status"], "fallback")
        self.assertEqual(event.status, NotificationEvent.Status.FALLBACK)
        delay.assert_called_once_with(fallback.pk)
        self.assertEqual(send_notification_event.run(event.pk)["status"], "skipped")
        self.assertEqual(NotificationEvent.objects.filter(provider="email").count(), 1)

    def test_expired_subscription_is_deactivated_without_logging_endpoint(self):
        user = get_user_model().objects.create_user("push-owner")
        subscription = PushSubscription.objects.create(
            owner=user,
            endpoint="https://push.example.test/subscription/secret-id",
            p256dh="Abc_123-xyz",
            auth="Def_456-xyz",
        )
        error = WebPushException("gone", response=SimpleNamespace(status_code=410))
        with patch("monitoring.notifications.webpush.validate_target_url"), patch(
            "monitoring.notifications.webpush.webpush", side_effect=error
        ), self.assertLogs("monitoring.notifications.webpush", level="WARNING") as captured:
            with self.assertRaises(WebPushDeliveryError):
                WebPushNotificationProvider().send_test_alert(user)
        subscription.refresh_from_db()
        self.assertFalse(subscription.active)
        self.assertIsNotNone(subscription.disabled_at)
        self.assertNotIn("secret-id", "\n".join(captured.output))
