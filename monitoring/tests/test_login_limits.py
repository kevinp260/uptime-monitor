import time

from django.contrib.auth import get_user_model
from django.core.cache import cache, caches
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse


@override_settings(LOGIN_FAILURE_LIMIT=3, LOGIN_FAILURE_LIMIT_ALL_USERS=5, LOGIN_LOCKOUT_SECONDS=900)
class LoginLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user("owner", password="right-password")

    def sign_in(self, password, username="owner"):
        return self.client.post(
            f"{reverse('two_factor:login')}?next={reverse('monitoring:dashboard')}",
            {
                "monitor_login_view-current_step": "auth",
                "auth-username": username,
                "auth-password": password,
            },
        )

    def assert_accepted(self, response):
        # The password step passed: the wizard moves on (here to TOTP enrollment).
        self.assertRedirects(response, reverse("two_factor:setup"), fetch_redirect_response=False)

    def test_counters_live_in_the_shared_database_cache(self):
        self.assertEqual(caches["default"].__class__.__name__, "DatabaseCache")
        self.assertIn("uptime_cache", connection.introspection.table_names())

    def test_right_password_works_after_a_couple_of_typos(self):
        self.sign_in("typo-1")
        self.sign_in("typo-2")
        self.assert_accepted(self.sign_in("right-password"))

    def test_username_is_locked_after_the_limit_even_for_the_right_password(self):
        for attempt in range(3):
            self.assertContains(self.sign_in(f"wrong-{attempt}"), "Please enter a correct")
        response = self.sign_in("right-password")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Too many failed sign-in attempts")
        self.assertContains(response, "15 minutes")

    def test_the_lock_ends_with_the_window(self):
        for attempt in range(3):
            self.sign_in(f"wrong-{attempt}")
        self.assertContains(self.sign_in("right-password"), "Too many failed sign-in attempts")
        # Move the window's end into the past instead of waiting 15 minutes.
        key = "login-failures:user:owner"
        entry = cache.get(key)
        cache.set(key, {**entry, "until": time.time() - 1}, 60)
        self.assert_accepted(self.sign_in("right-password"))

    def test_the_window_is_fixed_from_the_first_failure(self):
        self.sign_in("wrong")
        first_end = cache.get("login-failures:user:owner")["until"]
        self.sign_in("wrong-again")
        self.assertEqual(cache.get("login-failures:user:owner")["until"], first_end)
        self.assertAlmostEqual(first_end - time.time(), 900, delta=30)

    def test_usernames_are_matched_case_insensitively(self):
        for attempt in range(3):
            self.sign_in(f"wrong-{attempt}", username="OWNER")
        self.assertContains(self.sign_in("right-password"), "Too many failed sign-in attempts")

    def test_cycling_through_usernames_hits_the_overall_limit(self):
        for n in range(5):
            self.sign_in("wrong", username=f"guess-{n}")
        self.assertContains(self.sign_in("right-password"), "Too many failed sign-in attempts")

    def test_failures_are_logged_once_when_the_lock_starts(self):
        with self.assertLogs("monitoring.auth", level="WARNING") as logs:
            for attempt in range(4):
                self.sign_in(f"wrong-{attempt}")
        self.assertEqual(len(logs.records), 1)
        self.assertIn("username=owner", logs.output[0])

    def test_admin_login_goes_through_the_same_page(self):
        # The admin requires OTP and sends everyone to this two-factor login,
        # so the same limit covers it.
        response = self.client.get(reverse("admin:login"))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("two_factor:login")))
        # Posting a password to the admin's own login doesn't check it either.
        response = self.client.post(
            reverse("admin:login"), {"username": "owner", "password": "right-password"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("two_factor:login")))
