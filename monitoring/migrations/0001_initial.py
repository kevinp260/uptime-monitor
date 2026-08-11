import uuid

import django.core.validators
import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="Monitor",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=200)),
                ("url", models.URLField(max_length=2048)),
                ("enabled", models.BooleanField(default=True)),
                ("interval_seconds", models.PositiveIntegerField(default=300, validators=[django.core.validators.MinValueValidator(60), django.core.validators.MaxValueValidator(86400)])),
                ("timeout_seconds", models.PositiveIntegerField(default=10, validators=[django.core.validators.MinValueValidator(1), django.core.validators.MaxValueValidator(60)])),
                ("failure_threshold", models.PositiveIntegerField(default=2, validators=[django.core.validators.MinValueValidator(1), django.core.validators.MaxValueValidator(20)])),
                ("recovery_threshold", models.PositiveIntegerField(default=1, validators=[django.core.validators.MinValueValidator(1), django.core.validators.MaxValueValidator(20)])),
                ("expected_status_min", models.PositiveSmallIntegerField(default=200, validators=[django.core.validators.MinValueValidator(100), django.core.validators.MaxValueValidator(599)])),
                ("expected_status_max", models.PositiveSmallIntegerField(default=399, validators=[django.core.validators.MinValueValidator(100), django.core.validators.MaxValueValidator(599)])),
                ("follow_redirects", models.BooleanField(default=True)),
                ("last_checked_at", models.DateTimeField(blank=True, null=True)),
                ("next_check_at", models.DateTimeField(blank=True, db_index=True, null=True)),
                ("current_state", models.CharField(choices=[("UNKNOWN", "Unknown"), ("UP", "Up"), ("DOWN", "Down")], db_index=True, default="UNKNOWN", max_length=8)),
                ("last_status_code", models.PositiveSmallIntegerField(blank=True, null=True)),
                ("last_response_time_ms", models.PositiveIntegerField(blank=True, null=True)),
                ("last_error", models.CharField(blank=True, max_length=1000)),
                ("consecutive_failures", models.PositiveIntegerField(default=0)),
                ("consecutive_successes", models.PositiveIntegerField(default=0)),
                ("failure_streak_started_at", models.DateTimeField(blank=True, null=True)),
                ("check_lock_until", models.DateTimeField(blank=True, null=True)),
                ("check_lock_token", models.UUIDField(blank=True, editable=False, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={"ordering": ["name", "pk"]},
        ),
        migrations.CreateModel(
            name="CheckResult",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("execution_id", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("checked_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("success", models.BooleanField()),
                ("status_code", models.PositiveSmallIntegerField(blank=True, null=True)),
                ("response_time_ms", models.PositiveIntegerField(blank=True, null=True)),
                ("error_type", models.CharField(blank=True, choices=[("HTTP_ERROR", "HTTP error"), ("TIMEOUT", "Timeout"), ("DNS_ERROR", "DNS error"), ("CONNECTION_ERROR", "Connection error"), ("TLS_ERROR", "TLS error"), ("INVALID_URL", "Invalid URL"), ("UNKNOWN_ERROR", "Unknown error")], max_length=32)),
                ("error_message", models.CharField(blank=True, max_length=1000)),
                ("final_url", models.URLField(blank=True, max_length=2048)),
                ("monitor", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="checks", to="monitoring.monitor")),
            ],
            options={"ordering": ["-checked_at", "-pk"]},
        ),
        migrations.CreateModel(
            name="Incident",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("started_at", models.DateTimeField()),
                ("detected_at", models.DateTimeField()),
                ("resolved_at", models.DateTimeField(blank=True, null=True)),
                ("initial_error_type", models.CharField(blank=True, max_length=32)),
                ("initial_error_message", models.CharField(blank=True, max_length=1000)),
                ("initial_status_code", models.PositiveSmallIntegerField(blank=True, null=True)),
                ("last_error_type", models.CharField(blank=True, max_length=32)),
                ("last_error_message", models.CharField(blank=True, max_length=1000)),
                ("last_status_code", models.PositiveSmallIntegerField(blank=True, null=True)),
                ("failure_count", models.PositiveIntegerField(default=0)),
                ("recovery_count", models.PositiveIntegerField(default=0)),
                ("down_alert_sent_at", models.DateTimeField(blank=True, null=True)),
                ("recovery_alert_sent_at", models.DateTimeField(blank=True, null=True)),
                ("monitor", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="incidents", to="monitoring.monitor")),
            ],
            options={"ordering": ["-started_at", "-pk"]},
        ),
        migrations.CreateModel(
            name="NotificationEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("event_type", models.CharField(choices=[("DOWN", "Down"), ("RECOVERY", "Recovery")], max_length=12)),
                ("provider", models.CharField(default="email", max_length=32)),
                ("status", models.CharField(choices=[("PENDING", "Pending"), ("PROCESSING", "Processing"), ("SENT", "Sent"), ("FAILED", "Failed")], db_index=True, default="PENDING", max_length=16)),
                ("attempts", models.PositiveIntegerField(default=0)),
                ("next_attempt_at", models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
                ("claimed_until", models.DateTimeField(blank=True, null=True)),
                ("attempted_at", models.DateTimeField(blank=True, null=True)),
                ("sent_at", models.DateTimeField(blank=True, null=True)),
                ("error_message", models.CharField(blank=True, max_length=1000)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("incident", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="notification_events", to="monitoring.incident")),
            ],
            options={"ordering": ["created_at", "pk"]},
        ),
        migrations.AddIndex(model_name="monitor", index=models.Index(fields=["enabled", "next_check_at"], name="monitor_due_idx")),
        migrations.AddIndex(model_name="checkresult", index=models.Index(fields=["monitor", "checked_at"], name="check_monitor_time_idx")),
        migrations.AddIndex(model_name="checkresult", index=models.Index(fields=["checked_at"], name="check_time_idx")),
        migrations.AddIndex(model_name="checkresult", index=models.Index(fields=["success"], name="check_success_idx")),
        migrations.AddIndex(model_name="incident", index=models.Index(fields=["resolved_at", "started_at"], name="incident_status_time_idx")),
        migrations.AddConstraint(model_name="incident", constraint=models.UniqueConstraint(condition=models.Q(("resolved_at__isnull", True)), fields=("monitor",), name="one_open_incident_per_monitor")),
        migrations.AddConstraint(model_name="notificationevent", constraint=models.UniqueConstraint(fields=("incident", "event_type", "provider"), name="uniq_incident_notify_event")),
    ]
