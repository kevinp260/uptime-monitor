import json
import uuid
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from kvn_notify.models import Delivery
from monitoring.api import build_config
from monitoring.models import Agent, CheckResult, Incident, LocationStatus, Monitor
from monitoring.tests.alerting import email_alerts
from monitoring.tests.factories import create_monitor, force_otp_login


CONTRACT = Path(settings.BASE_DIR) / "agent" / "testdata" / "contract"


def load(name):
    return json.loads((CONTRACT / name).read_text())


def json_shape(value):
    """Structure of a JSON document: keys and value types, ignoring values."""
    if isinstance(value, dict):
        return {key: json_shape(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [json_shape(value[0])] if value else []
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    return type(value).__name__


def make_agent(name="Frankfurt"):
    agent = Agent(name=name)
    token = agent.set_new_token()
    agent.save()
    return agent, token


class AgentApiTestCase(TestCase):
    def setUp(self):
        self.agent, self.token = make_agent()
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {self.token}", "HTTP_USER_AGENT": "uptime-agent/0.1.0"}

    def post_results(self, results, **headers):
        return self.client.post(
            reverse("monitoring:agent_api_results"),
            data=json.dumps({"results": results}),
            content_type="application/json",
            **(headers or self.auth),
        )

    def result(self, monitor, **overrides):
        item = {
            "check_id": str(uuid.uuid4()),
            "monitor_id": monitor.pk,
            "checked_at": timezone.now().isoformat(),
            "success": True,
            "status_code": 200,
            "response_time_ms": 120,
            "error_type": "",
            "error_message": "",
            "final_url": monitor.url,
            "tls_expires_at": None,
            "tls_host": "",
        }
        item.update(overrides)
        return item


class AuthTests(AgentApiTestCase):
    def test_requires_valid_enabled_token(self):
        url = reverse("monitoring:agent_api_config")
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.get(url, HTTP_AUTHORIZATION="Bearer uma_wrong").status_code, 401)
        self.assertEqual(self.client.get(url, HTTP_AUTHORIZATION=f"Token {self.token}").status_code, 401)
        response = self.client.get(url, **self.auth)
        self.assertEqual(response.status_code, 200)
        self.agent.enabled = False
        self.agent.save()
        response = self.client.get(url, **self.auth)
        self.assertEqual(response.status_code, 401)
        self.assertIn("Bearer", response["WWW-Authenticate"])

    def test_token_is_stored_hashed_and_rotation_invalidates(self):
        self.assertNotIn(self.token, self.agent.token_hash)
        self.assertTrue(self.agent.token_hint.startswith("uma_"))
        new = self.agent.set_new_token()
        self.agent.save()
        self.assertIsNone(Agent.for_token(self.token))
        self.assertEqual(Agent.for_token(new), self.agent)

    def test_last_seen_and_version_are_recorded(self):
        self.client.get(reverse("monitoring:agent_api_config"), **self.auth)
        self.agent.refresh_from_db()
        self.assertIsNotNone(self.agent.last_seen_at)
        self.assertEqual(self.agent.last_version, "uptime-agent/0.1.0")
        self.assertEqual(self.agent.status, "online")

    def test_api_does_not_need_session_or_csrf(self):
        client = self.client_class(enforce_csrf_checks=True)
        monitor = create_monitor()
        response = client.post(
            reverse("monitoring:agent_api_results"),
            data=json.dumps({"results": [self.result(monitor)]}),
            content_type="application/json",
            **self.auth,
        )
        self.assertEqual(response.status_code, 200)


class ConfigTests(AgentApiTestCase):
    def test_lists_enabled_monitors_with_check_settings(self):
        create_monitor(name="On", keyword_present="Sign in")
        create_monitor(name="Off", enabled=False)
        response = self.client.get(reverse("monitoring:agent_api_config"), **self.auth)
        config = response.json()
        self.assertEqual([m["name"] for m in config["monitors"]], ["On"])
        self.assertEqual(config["monitors"][0]["keyword_present"], "Sign in")
        self.assertEqual(config["agent"]["name"], "Frankfurt")
        self.assertEqual(config["user_agent"], "SelfHostedUptimeMonitor/1.0")
        self.assertNotIn("Frankfurt", config["user_agent"])

    def test_etag_allows_cheap_polling(self):
        create_monitor()
        url = reverse("monitoring:agent_api_config")
        first = self.client.get(url, **self.auth)
        etag = first["ETag"]
        cached = self.client.get(url, HTTP_IF_NONE_MATCH=etag, **self.auth)
        self.assertEqual(cached.status_code, 304)
        self.assertEqual(cached.content, b"")
        create_monitor(name="New")
        changed = self.client.get(url, HTTP_IF_NONE_MATCH=etag, **self.auth)
        self.assertEqual(changed.status_code, 200)
        self.assertNotEqual(changed["ETag"], etag)


class ResultsTests(AgentApiTestCase):
    def test_accepts_results_and_records_location_state(self):
        monitor = create_monitor(current_state="UP")
        response = self.post_results(
            [
                self.result(monitor),
                self.result(
                    monitor,
                    success=False,
                    status_code=502,
                    error_type="HTTP_ERROR",
                    error_message="HTTP 502 Bad Gateway",
                    checked_at=(timezone.now() + timedelta(seconds=1)).isoformat(),
                ),
            ]
        )
        self.assertEqual(response.json(), {"accepted": 2, "duplicates": 0, "rejected": []})
        self.assertEqual(CheckResult.objects.filter(agent=self.agent).count(), 2)
        status = LocationStatus.objects.get(agent=self.agent)
        self.assertEqual((status.consecutive_failures, status.last_error), (1, "HTTP 502 Bad Gateway"))

    def test_resubmitting_is_idempotent(self):
        monitor = create_monitor()
        item = self.result(monitor)
        self.post_results([item])
        response = self.post_results([item])
        self.assertEqual(response.json(), {"accepted": 0, "duplicates": 1, "rejected": []})
        self.assertEqual(CheckResult.objects.count(), 1)

    def test_invalid_items_are_rejected_individually(self):
        monitor = create_monitor()
        disabled = create_monitor(name="Off", enabled=False)
        now = timezone.now()
        cases = [
            ({"check_id": "nope"}, "check_id must be a UUID"),
            ({"monitor_id": "1"}, "monitor_id must be an integer"),
            ({"monitor_id": disabled.pk}, "monitor does not exist or is disabled"),
            ({"success": "yes"}, "success must be true or false"),
            ({"checked_at": "2026-10-14 08:00"}, "checked_at must be an RFC 3339 timestamp with a timezone"),
            ({"checked_at": (now - timedelta(hours=2)).isoformat()}, "checked_at is too old"),
            ({"checked_at": (now + timedelta(minutes=10)).isoformat()}, "checked_at is in the future"),
            ({"status_code": 700}, "status_code must be an integer between 100 and 599 or null"),
            ({"response_time_ms": -1}, "response_time_ms must be an integer"),
            ({"success": False, "error_type": "WEIRD"}, "error_type must be one of"),
            ({"error_type": "TIMEOUT"}, "a successful result must not have error_type"),
            ({"tls_expires_at": "soon"}, "tls_expires_at must be an RFC 3339 timestamp"),
        ]
        items = [self.result(monitor, **override) for override, _ in cases] + [self.result(monitor)]
        body = self.post_results(items).json()
        self.assertEqual(body["accepted"], 1)
        self.assertEqual([r["index"] for r in body["rejected"]], list(range(len(cases))))
        for rejected, (_, message) in zip(body["rejected"], cases):
            self.assertIn(message, rejected["error"])

    def test_envelope_errors(self):
        url = reverse("monitoring:agent_api_results")
        self.assertEqual(self.client.post(url, data="not json", content_type="application/json", **self.auth).status_code, 400)
        self.assertEqual(self.client.post(url, data="{}", content_type="application/json", **self.auth).status_code, 400)
        too_many = json.dumps({"results": [{}] * (settings.AGENT_MAX_BATCH + 1)})
        self.assertEqual(self.client.post(url, data=too_many, content_type="application/json", **self.auth).status_code, 413)
        self.assertEqual(self.client.get(url, **self.auth).status_code, 405)

    @override_settings(WEB_PUSH_ENABLED=False)
    @email_alerts
    def test_outage_confirmed_by_agent_queues_alert(self):
        monitor = create_monitor(current_state="UP", failure_threshold=1)
        from monitoring.services.checker import CheckOutcome
        from monitoring.services.state_machine import record_check_outcome

        record_check_outcome(monitor.pk, uuid.uuid4(), CheckOutcome(False, 502, 50, "HTTP_ERROR", "HTTP 502"))
        self.assertEqual(Monitor.objects.get(pk=monitor.pk).current_state, "DOWN")  # alone, before the agent exists
        Incident.objects.all().delete()
        Monitor.objects.filter(pk=monitor.pk).update(current_state="UP")

        failing = self.result(
            monitor, success=False, status_code=None, error_type="TIMEOUT", error_message="Request exceeded 10 seconds"
        )
        with patch("kvn_notify.tasks.send_deliveries.delay") as delay, self.captureOnCommitCallbacks(execute=True):
            body = self.post_results([failing]).json()
        self.assertEqual(body["accepted"], 1)
        incident = Incident.objects.get()
        self.assertEqual(incident.detected_from, "Frankfurt, Monitor server")
        delay.assert_called_once()

    @email_alerts
    def test_broker_outage_does_not_lose_results(self):
        monitor = create_monitor(current_state="UP", failure_threshold=1)
        failing = self.result(monitor, success=False, error_type="TIMEOUT", error_message="timeout", status_code=None)
        with (
            patch("kvn_notify.tasks.send_deliveries.delay", side_effect=ConnectionError("redis down")),
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.assertEqual(self.post_results([failing]).json()["accepted"], 1)
        # The alert waits in the queue; the periodic sweep sends it once Redis is back.
        self.assertTrue(Delivery.objects.filter(status=Delivery.Status.PENDING).exists())


class ContractTests(AgentApiTestCase):
    """The Go agent's tests decode the same fixtures, so both sides agree on the format."""

    def test_error_types_fixture_matches_model(self):
        self.assertEqual(load("error_types.json"), sorted(c for c, _ in CheckResult.ErrorType.choices))

    def test_config_fixture_matches_real_config_shape(self):
        create_monitor(keyword_present="Sign in")
        self.assertEqual(json_shape(build_config(self.agent)), json_shape(load("config.json")))

    def test_results_fixture_is_accepted_and_response_matches(self):
        Monitor.objects.create(pk=1, name="Expenshare", url="https://expenshare.net/", next_check_at=timezone.now())
        Monitor.objects.create(pk=2, name="PetPal API", url="https://api.petpal.app/health/ready/", enabled=False)
        request = load("results_request.json")
        now = timezone.now()
        for offset, item in enumerate(request["results"]):
            item["checked_at"] = (now - timedelta(seconds=10 - offset)).isoformat()
        response = self.post_results(request["results"])
        self.assertEqual(response.json(), load("results_response.json"))
        self.assertEqual(json_shape(response.json()), json_shape(load("results_response.json")))


class AgentPageTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("owner", password="test-password")
        force_otp_login(self.client, self.user)
        self.url = reverse("monitoring:agent_list")

    def test_create_shows_token_once(self):
        response = self.client.post(self.url, {"name": "  Frankfurt   VPS "}, follow=True)
        agent = Agent.objects.get()
        self.assertEqual(agent.name, "Frankfurt VPS")
        token = response.context["new_token"]
        self.assertTrue(token.startswith("uma_"))
        self.assertEqual(Agent.for_token(token), agent)
        self.assertContains(response, f"UPTIME_AGENT_TOKEN={token}")
        again = self.client.get(self.url)
        self.assertNotContains(again, token)
        self.assertContains(again, "NOT CONNECTED")

    def test_validation(self):
        make_agent("Frankfurt")
        for name, message in [
            ("", "Enter a name"),
            ("frankfurt", "already exists"),
            ("Frankfurt", "already exists"),
            ("Monitor server", "built-in checker"),
            ("x" * 61, "at most 60"),
        ]:
            response = self.client.post(self.url, {"name": name})
            if message:
                self.assertContains(response, message)

    def test_rotate_toggle_and_delete(self):
        agent, old = make_agent("Frankfurt")
        response = self.client.post(reverse("monitoring:agent_rotate", args=[agent.pk]), follow=True)
        self.assertIsNone(Agent.for_token(old))
        self.assertEqual(Agent.for_token(response.context["new_token"]), agent)
        self.client.post(reverse("monitoring:agent_toggle", args=[agent.pk]))
        agent.refresh_from_db()
        self.assertFalse(agent.enabled)
        self.assertContains(self.client.get(reverse("monitoring:agent_delete", args=[agent.pk])), "Delete agent Frankfurt?")
        self.client.post(reverse("monitoring:agent_delete", args=[agent.pk]))
        self.assertFalse(Agent.objects.exists())

    def test_pages_require_otp(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_monitor_page_shows_locations(self):
        monitor = create_monitor(current_state="UP")
        agent, _ = make_agent("Frankfurt")
        from monitoring.services.checker import CheckOutcome
        from monitoring.services.state_machine import record_check_outcome

        record_check_outcome(monitor.pk, uuid.uuid4(), CheckOutcome(True, 200, 80))
        record_check_outcome(monitor.pk, uuid.uuid4(), CheckOutcome(False, 502, 60, "HTTP_ERROR", "HTTP 502"), agent=agent)
        response = self.client.get(reverse("monitoring:monitor_detail", args=[monitor.pk]))
        self.assertContains(response, "DOWN needs 2 of 2 active locations")
        self.assertContains(response, "1 failed in a row")
        history = self.client.get(reverse("monitoring:check_history", args=[monitor.pk]))
        self.assertContains(history, "<td>Frankfurt</td>", html=True)

    def test_dashboard_flags_partial_failures(self):
        monitor = create_monitor(current_state="UP", failure_threshold=1)
        agent, _ = make_agent("Frankfurt")
        from monitoring.services.checker import CheckOutcome
        from monitoring.services.state_machine import record_check_outcome

        record_check_outcome(monitor.pk, uuid.uuid4(), CheckOutcome(True, 200, 80))
        record_check_outcome(monitor.pk, uuid.uuid4(), CheckOutcome(False, 502, 60, "HTTP_ERROR", "HTTP 502"), agent=agent)
        response = self.client.get(reverse("monitoring:dashboard"))
        self.assertContains(response, "Failing from Frankfurt")
