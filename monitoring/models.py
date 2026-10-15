import hashlib
import secrets
import uuid
from datetime import timedelta
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Monitor(models.Model):
    class State(models.TextChoices):
        UNKNOWN = "UNKNOWN", "Unknown"
        UP = "UP", "Up"
        DOWN = "DOWN", "Down"

    name = models.CharField(max_length=200)
    url = models.URLField(max_length=2048)
    enabled = models.BooleanField(default=True)
    interval_seconds = models.PositiveIntegerField(
        default=300, validators=[MinValueValidator(60), MaxValueValidator(86400)]
    )
    timeout_seconds = models.PositiveIntegerField(
        default=10, validators=[MinValueValidator(1), MaxValueValidator(60)]
    )
    failure_threshold = models.PositiveIntegerField(
        default=2, validators=[MinValueValidator(1), MaxValueValidator(20)]
    )
    recovery_threshold = models.PositiveIntegerField(
        default=1, validators=[MinValueValidator(1), MaxValueValidator(20)]
    )
    expected_status_min = models.PositiveSmallIntegerField(
        default=200, validators=[MinValueValidator(100), MaxValueValidator(599)]
    )
    expected_status_max = models.PositiveSmallIntegerField(
        default=399, validators=[MinValueValidator(100), MaxValueValidator(599)]
    )
    follow_redirects = models.BooleanField(default=True)
    slow_alerts_enabled = models.BooleanField(default=True)
    slow_threshold_ms = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(50), MaxValueValidator(120000)],
        help_text="Leave blank to derive the threshold from this monitor's own 7-day response times.",
    )
    # Optional content checks. The body is only downloaded (and capped) when one is set.
    keyword_present = models.CharField(max_length=200, blank=True)
    keyword_absent = models.CharField(max_length=200, blank=True)
    json_path = models.CharField(max_length=200, blank=True)
    json_expected = models.CharField(max_length=200, blank=True)

    last_checked_at = models.DateTimeField(null=True, blank=True)
    next_check_at = models.DateTimeField(null=True, blank=True, db_index=True)
    current_state = models.CharField(max_length=8, choices=State.choices, default=State.UNKNOWN, db_index=True)
    last_status_code = models.PositiveSmallIntegerField(null=True, blank=True)
    last_response_time_ms = models.PositiveIntegerField(null=True, blank=True)
    last_error = models.CharField(max_length=1000, blank=True)
    consecutive_failures = models.PositiveIntegerField(default=0)
    consecutive_successes = models.PositiveIntegerField(default=0)
    failure_streak_started_at = models.DateTimeField(null=True, blank=True)
    check_lock_until = models.DateTimeField(null=True, blank=True)
    check_lock_token = models.UUIDField(null=True, blank=True, editable=False)

    # TLS certificate of the soonest-expiring HTTPS hop seen on the latest healthy check.
    tls_expires_at = models.DateTimeField(null=True, blank=True)
    tls_host = models.CharField(max_length=253, blank=True)

    # Cached 7-day response-time baseline (successful checks only), refreshed hourly.
    latency_baseline_ms = models.PositiveIntegerField(null=True, blank=True)
    latency_baseline_p95_ms = models.PositiveIntegerField(null=True, blank=True)
    latency_baseline_at = models.DateTimeField(null=True, blank=True)
    # Set when the URL changes: older checks belong to another target and are ignored
    # for the speed baseline and slow-response alerts.
    baseline_reset_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "pk"]
        indexes = [models.Index(fields=["enabled", "next_check_at"], name="monitor_due_idx")]

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        from monitoring.services.url_safety import UnsafeTargetError, validate_target_url

        try:
            validate_target_url(self.url, resolve=False)
        except UnsafeTargetError as exc:
            raise ValidationError({"url": str(exc)}) from exc
        if self.expected_status_min > self.expected_status_max:
            raise ValidationError({"expected_status_max": "Must be at least the minimum status."})
        from monitoring.services.content_checks import parse_json_path

        if self.json_path.strip():
            try:
                parse_json_path(self.json_path)
            except ValueError as exc:
                raise ValidationError({"json_path": str(exc)}) from exc
        elif self.json_expected.strip():
            raise ValidationError({"json_path": "Enter the JSON field to compare with the expected value."})

    @property
    def display_state(self):
        return self.current_state if self.enabled else "DISABLED"

    @property
    def has_content_checks(self):
        return bool(self.keyword_present.strip() or self.keyword_absent.strip() or self.json_path.strip())


class Agent(models.Model):
    """A remote checker (the Go agent) that checks monitors from another location."""

    TOKEN_PREFIX = "uma_"
    ONLINE_WITHIN = timedelta(minutes=3)

    name = models.CharField(max_length=60, unique=True, help_text="Shown as the location, e.g. Frankfurt VPS.")
    token_hash = models.CharField(max_length=64, unique=True, editable=False)
    token_hint = models.CharField(max_length=16, editable=False, blank=True)
    enabled = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    last_version = models.CharField(max_length=80, blank=True)

    class Meta:
        ordering = ["name", "pk"]

    def __str__(self):
        return self.name

    @staticmethod
    def hash_token(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def set_new_token(self):
        """Generate a token, store only its hash, and return the plaintext once."""
        token = self.TOKEN_PREFIX + secrets.token_urlsafe(32)
        self.token_hash = self.hash_token(token)
        self.token_hint = f"{token[:8]}…"
        return token

    @classmethod
    def for_token(cls, token):
        if not token or not token.startswith(cls.TOKEN_PREFIX) or len(token) > 200:
            return None
        return cls.objects.filter(token_hash=cls.hash_token(token), enabled=True).first()

    @property
    def status(self):
        if not self.enabled:
            return "disabled"
        if not self.last_seen_at:
            return "never"
        return "online" if timezone.now() - self.last_seen_at <= self.ONLINE_WITHIN else "offline"


class CheckResult(models.Model):
    class ErrorType(models.TextChoices):
        HTTP_ERROR = "HTTP_ERROR", "HTTP error"
        TIMEOUT = "TIMEOUT", "Timeout"
        DNS_ERROR = "DNS_ERROR", "DNS error"
        CONNECTION_ERROR = "CONNECTION_ERROR", "Connection error"
        TLS_ERROR = "TLS_ERROR", "TLS error"
        INVALID_URL = "INVALID_URL", "Invalid URL"
        CONTENT_ERROR = "CONTENT_ERROR", "Content check failed"
        UNKNOWN_ERROR = "UNKNOWN_ERROR", "Unknown error"

    execution_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    monitor = models.ForeignKey(Monitor, on_delete=models.CASCADE, related_name="checks")
    # Null means the built-in Celery checker on the monitoring server.
    agent = models.ForeignKey(Agent, on_delete=models.CASCADE, related_name="checks", null=True, blank=True)
    checked_at = models.DateTimeField(default=timezone.now)
    success = models.BooleanField()
    status_code = models.PositiveSmallIntegerField(null=True, blank=True)
    response_time_ms = models.PositiveIntegerField(null=True, blank=True)
    error_type = models.CharField(max_length=32, choices=ErrorType.choices, blank=True)
    error_message = models.CharField(max_length=1000, blank=True)
    final_url = models.URLField(max_length=2048, blank=True)

    class Meta:
        ordering = ["-checked_at", "-pk"]
        indexes = [
            models.Index(fields=["monitor", "checked_at"], name="check_monitor_time_idx"),
            models.Index(fields=["checked_at"], name="check_time_idx"),
            models.Index(fields=["success"], name="check_success_idx"),
        ]

    def __str__(self):
        return f"{self.monitor} at {self.checked_at:%Y-%m-%d %H:%M:%S}"


class LocationStatus(models.Model):
    """Per-location outage state for one monitor.

    Every location (the built-in checker, agent=None, and each agent) runs the same
    failure/recovery threshold rules on its own checks. The monitor is DOWN when a
    majority of locations that reported recently see it DOWN.
    """

    monitor = models.ForeignKey(Monitor, on_delete=models.CASCADE, related_name="locations")
    agent = models.ForeignKey(Agent, on_delete=models.CASCADE, related_name="statuses", null=True, blank=True)
    state = models.CharField(max_length=8, choices=Monitor.State.choices, default=Monitor.State.UNKNOWN)
    consecutive_failures = models.PositiveIntegerField(default=0)
    consecutive_successes = models.PositiveIntegerField(default=0)
    failure_streak_started_at = models.DateTimeField(null=True, blank=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    last_success = models.BooleanField(null=True, blank=True)
    last_status_code = models.PositiveSmallIntegerField(null=True, blank=True)
    last_response_time_ms = models.PositiveIntegerField(null=True, blank=True)
    last_error = models.CharField(max_length=1000, blank=True)
    tls_expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["monitor", "pk"]  # no join here: rows are locked with SELECT ... FOR UPDATE
        constraints = [
            models.UniqueConstraint(
                fields=["monitor"], condition=Q(agent__isnull=True), name="one_primary_location_per_monitor"
            ),
            models.UniqueConstraint(
                fields=["monitor", "agent"], condition=Q(agent__isnull=False), name="one_status_per_monitor_agent"
            ),
        ]

    def __str__(self):
        return f"{self.monitor} from {self.location_name}"

    @property
    def location_name(self):
        return self.agent.name if self.agent_id else settings.PRIMARY_LOCATION_NAME

    @property
    def is_primary(self):
        return self.agent_id is None

    def is_fresh(self, now=None, monitor=None):
        if not self.last_checked_at:
            return False
        return (now or timezone.now()) - self.last_checked_at <= stale_after(monitor or self.monitor)


def stale_after(monitor):
    """How long a location's last result still counts toward the majority vote."""
    return timedelta(seconds=max(3 * monitor.interval_seconds, monitor.interval_seconds + 300))


class Incident(models.Model):
    monitor = models.ForeignKey(Monitor, on_delete=models.CASCADE, related_name="incidents")
    started_at = models.DateTimeField()
    detected_at = models.DateTimeField()
    resolved_at = models.DateTimeField(null=True, blank=True)
    initial_error_type = models.CharField(max_length=32, blank=True)
    initial_error_message = models.CharField(max_length=1000, blank=True)
    initial_status_code = models.PositiveSmallIntegerField(null=True, blank=True)
    last_error_type = models.CharField(max_length=32, blank=True)
    last_error_message = models.CharField(max_length=1000, blank=True)
    last_status_code = models.PositiveSmallIntegerField(null=True, blank=True)
    failure_count = models.PositiveIntegerField(default=0)
    recovery_count = models.PositiveIntegerField(default=0)
    down_alert_sent_at = models.DateTimeField(null=True, blank=True)
    recovery_alert_sent_at = models.DateTimeField(null=True, blank=True)
    # Comma-separated location names that saw the outage when it was confirmed.
    detected_from = models.CharField(max_length=500, blank=True)
    last_response_time_ms = models.PositiveIntegerField(null=True, blank=True)
    # The check that ended the outage, which may come from a different location than
    # the built-in checker's latest result.
    recovered_from = models.CharField(max_length=100, blank=True)
    recovery_status_code = models.PositiveSmallIntegerField(null=True, blank=True)
    recovery_response_time_ms = models.PositiveIntegerField(null=True, blank=True)
    # Closed because the monitor was turned off, not because the site recovered:
    # resolved_at is when monitoring stopped and no recovery alert is sent.
    monitoring_stopped = models.BooleanField(default=False)

    class Meta:
        ordering = ["-started_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["monitor"],
                condition=Q(resolved_at__isnull=True),
                name="one_open_incident_per_monitor",
            )
        ]
        indexes = [models.Index(fields=["resolved_at", "started_at"], name="incident_status_time_idx")]

    def __str__(self):
        return f"Incident {self.pk} — {self.monitor}"

    @property
    def duration(self):
        return (self.resolved_at or timezone.now()) - self.started_at


class MonitorWarning(models.Model):
    """A non-outage problem: the site is UP, but something needs attention."""

    class Kind(models.TextChoices):
        SSL_EXPIRY = "SSL_EXPIRY", "Certificate expiring"
        SLOW_RESPONSE = "SLOW_RESPONSE", "Slow responses"

    monitor = models.ForeignKey(Monitor, on_delete=models.CASCADE, related_name="health_warnings")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    opened_at = models.DateTimeField()
    resolved_at = models.DateTimeField(null=True, blank=True)
    detail = models.CharField(max_length=500, blank=True)
    observed_ms = models.PositiveIntegerField(null=True, blank=True)
    threshold_ms = models.PositiveIntegerField(null=True, blank=True)
    baseline_ms = models.PositiveIntegerField(null=True, blank=True)
    certificate_expires_at = models.DateTimeField(null=True, blank=True)
    certificate_host = models.CharField(max_length=253, blank=True)

    class Meta:
        ordering = ["-opened_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["monitor", "kind"],
                condition=Q(resolved_at__isnull=True),
                name="one_open_warning_per_monitor_kind",
            )
        ]

    def __str__(self):
        return f"{self.get_kind_display()} — {self.monitor}"

    @property
    def duration(self):
        return (self.resolved_at or timezone.now()) - self.opened_at


class NotificationEvent(models.Model):
    class EventType(models.TextChoices):
        DOWN = "DOWN", "Down"
        RECOVERY = "RECOVERY", "Recovery"
        WARNING = "WARNING", "Warning opened"
        WARNING_CLEARED = "WARNING_CLEARED", "Warning cleared"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        PROCESSING = "PROCESSING", "Processing"
        SENT = "SENT", "Sent"
        FAILED = "FAILED", "Failed"
        FALLBACK = "FALLBACK", "Fell back to another provider"
        CANCELLED = "CANCELLED", "Cancelled (no longer relevant)"

    incident = models.ForeignKey(
        Incident, on_delete=models.CASCADE, related_name="notification_events", null=True, blank=True
    )
    warning = models.ForeignKey(
        MonitorWarning, on_delete=models.CASCADE, related_name="notification_events", null=True, blank=True
    )
    event_type = models.CharField(max_length=20, choices=EventType.choices)
    provider = models.CharField(max_length=32, default="email")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING, db_index=True)
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now, db_index=True)
    claimed_until = models.DateTimeField(null=True, blank=True)
    attempted_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    error_message = models.CharField(max_length=1000, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["incident", "event_type", "provider"],
                condition=Q(incident__isnull=False),
                name="uniq_incident_notify_event",
            ),
            models.UniqueConstraint(
                fields=["warning", "event_type", "provider"],
                condition=Q(warning__isnull=False),
                name="uniq_warning_notify_event",
            ),
            models.CheckConstraint(
                condition=(
                    Q(incident__isnull=False, warning__isnull=True)
                    | Q(incident__isnull=True, warning__isnull=False)
                ),
                name="notify_event_has_one_subject",
            ),
        ]

    @property
    def monitor(self):
        return self.incident.monitor if self.incident_id else self.warning.monitor

    def mark_retry(self, message):
        now = timezone.now()
        self.status = self.Status.FAILED
        self.attempted_at = now
        self.claimed_until = None
        self.error_message = str(message)[:1000]
        self.next_attempt_at = now + timedelta(seconds=min(3600, 60 * (2 ** min(self.attempts, 5))))


class PushSubscription(models.Model):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="push_subscriptions",
    )
    endpoint = models.URLField(max_length=4096, unique=True)
    p256dh = models.CharField(max_length=512)
    auth = models.CharField(max_length=256)
    device_label = models.CharField(max_length=120, blank=True)
    user_agent = models.CharField(max_length=500, blank=True)
    active = models.BooleanField(default=True, db_index=True)
    last_seen_at = models.DateTimeField(default=timezone.now)
    disabled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-active", "-last_seen_at", "-pk"]

    def __str__(self):
        label = self.device_label or "browser"
        return f"Push subscription {self.pk or 'new'} ({label})"

    def clean(self):
        super().clean()
        from monitoring.services.url_safety import UnsafeTargetError, validate_target_url

        if urlsplit(self.endpoint).scheme != "https":
            raise ValidationError({"endpoint": "Push subscription endpoints must use HTTPS."})
        try:
            validate_target_url(self.endpoint, resolve=False, allow_private=False)
        except UnsafeTargetError as exc:
            raise ValidationError({"endpoint": str(exc)}) from exc
