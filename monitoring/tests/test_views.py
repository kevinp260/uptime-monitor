from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from monitoring.models import CheckResult, Monitor
from monitoring.tests.factories import create_monitor, force_otp_login


class ViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("owner", password="test-password")

    def test_health_endpoint_is_public_and_minimal(self):
        response = self.client.get(reverse("healthz"))
        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(response.content, {"status": "ok"})

    def test_pwa_manifest_is_public_and_installable(self):
        response = self.client.get(reverse("pwa_manifest"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["Content-Type"].startswith("application/manifest+json"))
        manifest = response.json()
        self.assertEqual(manifest["start_url"], "/")
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual({icon["sizes"] for icon in manifest["icons"]}, {"192x192", "512x512"})
        self.assertIn("maskable", manifest["icons"][1]["purpose"])

    def test_service_worker_is_public_and_does_not_cache_private_pages(self):
        response = self.client.get(reverse("service_worker"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["Content-Type"].startswith("application/javascript"))
        self.assertEqual(response.headers["Service-Worker-Allowed"], "/")
        self.assertContains(response, "Authenticated monitor and incident pages are deliberately never cached")
        self.assertContains(response, "/static/ui-icons.css")
        self.assertContains(response, "/static/icons/lucide/chevron-down.svg")
        self.assertNotContains(response, 'caches.put(request')

    def test_offline_page_is_public_and_generic(self):
        response = self.client.get(reverse("pwa_offline"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Uptime Monitor is offline")

    def test_dashboard_requires_login(self):
        response = self.client.get(reverse("monitoring:dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("two_factor:login"), response.url)

    def test_login_page_exposes_pwa_metadata(self):
        response = self.client.get(reverse("two_factor:login"))
        self.assertContains(response, reverse("pwa_manifest"))
        self.assertContains(response, "/static/pwa.js")

    def test_password_only_session_cannot_open_dashboard(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("monitoring:dashboard"))
        self.assertRedirects(
            response,
            f"{reverse('two_factor:login')}?next={reverse('monitoring:dashboard')}",
            fetch_redirect_response=False,
        )

    def test_authenticated_header_exposes_all_destinations_with_icons(self):
        force_otp_login(self.client, self.user)

        response = self.client.get(reverse("monitoring:dashboard"))

        self.assertContains(response, reverse("monitoring:incident_history"))
        self.assertContains(response, reverse("monitoring:notification_settings"))
        self.assertContains(response, reverse("two_factor:profile"))
        self.assertContains(response, 'aria-label="Incidents"')
        self.assertContains(response, 'href="#icon-triangle-alert"')
        self.assertContains(response, "/static/ui-icons.css")

    def test_dashboard_has_instant_search_over_name_and_url(self):
        create_monitor(name="Oddy Admin", url="https://Admin.Example.com/login/")
        force_otp_login(self.client, self.user)

        response = self.client.get(reverse("monitoring:dashboard"))

        self.assertContains(response, "data-monitor-search")
        self.assertContains(response, 'aria-label="Search monitors"')
        self.assertContains(response, 'href="#icon-search"')
        self.assertContains(response, 'data-search="oddy admin https://admin.example.com/login/"')
        self.assertContains(response, "/static/monitor-search.js")

    def test_dashboard_search_text_is_escaped(self):
        create_monitor(name='Quote " <b>site</b>')
        force_otp_login(self.client, self.user)

        response = self.client.get(reverse("monitoring:dashboard"))

        self.assertContains(response, 'data-search="quote &quot; &lt;b&gt;site&lt;/b&gt; ')
        self.assertNotContains(response, "<b>site</b>")

    def test_security_page_uses_the_same_complete_header(self):
        force_otp_login(self.client, self.user)

        response = self.client.get(reverse("two_factor:profile"))

        self.assertContains(response, reverse("monitoring:incident_history"))
        self.assertContains(response, 'aria-label="Monitors"')
        self.assertContains(response, 'aria-label="Sign out"')

    def test_incident_date_filters_use_padded_calendar_icons(self):
        force_otp_login(self.client, self.user)

        response = self.client.get(reverse("monitoring:incident_history"))

        self.assertContains(response, 'class="date-control"', count=2)
        self.assertContains(response, 'href="#icon-calendar"', count=2)

    def test_authenticated_user_can_create_database_backed_monitor(self):
        force_otp_login(self.client, self.user)
        response = self.client.post(
            reverse("monitoring:monitor_create"),
            {
                "name": "Production API",
                "url": "https://api.example.com/healthz",
                "enabled": "on",
                "interval_seconds": "300",
                "timeout_seconds": "10",
                "failure_threshold": "2",
                "recovery_threshold": "1",
                "expected_status_min": "200",
                "expected_status_max": "399",
                "follow_redirects": "on",
            },
        )
        monitor = Monitor.objects.get()
        self.assertRedirects(response, reverse("monitoring:monitor_detail", args=[monitor.pk]))
        self.assertEqual(monitor.name, "Production API")
        self.assertIsNotNone(monitor.next_check_at)

    @override_settings(ALLOW_PRIVATE_TARGETS=False)
    def test_private_literal_cannot_be_registered(self):
        force_otp_login(self.client, self.user)
        response = self.client.post(
            reverse("monitoring:monitor_create"),
            {
                "name": "Metadata",
                "url": "http://169.254.169.254/latest/meta-data",
                "enabled": "on",
                "interval_seconds": "300",
                "timeout_seconds": "10",
                "failure_threshold": "2",
                "recovery_threshold": "1",
                "expected_status_min": "200",
                "expected_status_max": "399",
                "follow_redirects": "on",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Private, local, and reserved")
        self.assertFalse(Monitor.objects.exists())

    def test_check_now_enqueues_background_task(self):
        force_otp_login(self.client, self.user)
        monitor = create_monitor()
        with patch("monitoring.views.check_monitor.delay") as delay:
            response = self.client.post(reverse("monitoring:monitor_check_now", args=[monitor.pk]))
        self.assertRedirects(response, reverse("monitoring:monitor_detail", args=[monitor.pk]))
        delay.assert_called_once()

    def _check_now(self, monitor):
        with patch("monitoring.views.check_monitor.delay") as delay:
            response = self.client.post(reverse("monitoring:monitor_check_now", args=[monitor.pk]), follow=True)
        return response, delay.call_args.args[1]

    def test_check_now_shows_progress_until_the_result_is_recorded(self):
        force_otp_login(self.client, self.user)
        monitor = create_monitor()
        response, execution_id = self._check_now(monitor)
        self.assertContains(response, 'id="check-progress"')
        self.assertContains(response, "check-progress.js")
        self.assertContains(response, "Checking…")
        self.assertNotContains(response, "data-autorefresh")  # the progress script reloads instead

        status_url = reverse("monitoring:monitor_check_status", args=[monitor.pk])
        status = self.client.get(status_url).json()
        self.assertTrue(status["pending"])
        self.assertFalse(status["running"])

        Monitor.objects.filter(pk=monitor.pk).update(check_lock_until=timezone.now() + timedelta(seconds=30))
        self.assertTrue(self.client.get(status_url).json()["running"])

        CheckResult.objects.create(
            monitor=monitor, execution_id=execution_id, success=True, status_code=200, response_time_ms=132
        )
        status = self.client.get(status_url).json()
        self.assertEqual(status, {"pending": False, "result": {"success": True, "summary": "Up · 200 · 132 ms"}})

        # Finished: the reload shows the normal page again.
        response = self.client.get(reverse("monitoring:monitor_detail", args=[monitor.pk]))
        self.assertNotContains(response, 'id="check-progress"')
        self.assertContains(response, 'data-autorefresh="60"')

    def test_check_now_finished_before_the_page_loaded(self):
        force_otp_login(self.client, self.user)
        monitor = create_monitor()
        with patch("monitoring.views.check_monitor.delay") as delay:
            delay.side_effect = lambda pk, execution: CheckResult.objects.create(
                monitor_id=pk,
                execution_id=execution,
                success=False,
                status_code=503,
                error_type=CheckResult.ErrorType.HTTP_ERROR,
                response_time_ms=80,
            )
            response = self.client.post(reverse("monitoring:monitor_check_now", args=[monitor.pk]), follow=True)
        self.assertNotContains(response, 'id="check-progress"')
        self.assertContains(response, "Checked just now: Down · 503 · HTTP error · 80 ms.")

    def test_check_now_counts_a_check_that_was_already_running(self):
        force_otp_login(self.client, self.user)
        monitor = create_monitor()
        self._check_now(monitor)
        # The queued check was skipped because a scheduled one held the lock; its result counts.
        CheckResult.objects.create(monitor=monitor, success=True, status_code=200, response_time_ms=90)
        status = self.client.get(reverse("monitoring:monitor_check_status", args=[monitor.pk])).json()
        self.assertFalse(status["pending"])
        self.assertTrue(status["result"]["success"])

    def test_check_now_progress_is_forgotten_after_a_while(self):
        force_otp_login(self.client, self.user)
        monitor = create_monitor()
        self._check_now(monitor)
        later = timezone.now() + timedelta(minutes=11)
        with patch("monitoring.views.timezone.now", return_value=later):
            response = self.client.get(reverse("monitoring:monitor_detail", args=[monitor.pk]))
        self.assertNotContains(response, 'id="check-progress"')
        status = self.client.get(reverse("monitoring:monitor_check_status", args=[monitor.pk])).json()
        self.assertEqual(status, {"pending": False, "result": None})

    def test_check_status_requires_two_factor(self):
        monitor = create_monitor()
        self.client.force_login(self.user)
        response = self.client.get(reverse("monitoring:monitor_check_status", args=[monitor.pk]))
        self.assertEqual(response.status_code, 302)

    def test_toggle_requires_post(self):
        force_otp_login(self.client, self.user)
        monitor = create_monitor()
        with self.assertLogs("django.request", level="WARNING"):
            response = self.client.get(reverse("monitoring:monitor_toggle", args=[monitor.pk]))
        self.assertEqual(response.status_code, 405)

    def test_check_history_is_paginated(self):
        force_otp_login(self.client, self.user)
        monitor = create_monitor()
        response = self.client.get(reverse("monitoring:check_history", args=[monitor.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page_obj"].paginator.per_page, 50)
