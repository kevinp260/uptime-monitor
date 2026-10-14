from django.contrib import admin

from .models import (
    Agent,
    CheckResult,
    Incident,
    LocationStatus,
    Monitor,
    MonitorWarning,
    NotificationEvent,
    PushSubscription,
)


@admin.register(Monitor)
class MonitorAdmin(admin.ModelAdmin):
    list_display = ("name", "url", "enabled", "current_state", "last_checked_at", "next_check_at")
    list_filter = ("enabled", "current_state")
    search_fields = ("name", "url")


@admin.register(Agent)
class AgentAdmin(admin.ModelAdmin):
    list_display = ("name", "enabled", "last_seen_at", "last_version", "token_hint", "created_at")
    list_filter = ("enabled",)
    readonly_fields = ("token_hint", "last_seen_at", "last_version", "created_at")
    exclude = ("token_hash",)

    def has_add_permission(self, request):
        return False  # tokens are issued from the Agents page, which shows them once


@admin.register(LocationStatus)
class LocationStatusAdmin(admin.ModelAdmin):
    list_display = ("monitor", "agent", "state", "consecutive_failures", "last_checked_at", "last_response_time_ms")
    list_filter = ("state",)


@admin.register(CheckResult)
class CheckResultAdmin(admin.ModelAdmin):
    list_display = ("monitor", "agent", "checked_at", "success", "status_code", "response_time_ms", "error_type")
    list_filter = ("success", "error_type", "agent")
    readonly_fields = ("execution_id",)


@admin.register(Incident)
class IncidentAdmin(admin.ModelAdmin):
    list_display = ("id", "monitor", "started_at", "detected_at", "resolved_at", "down_alert_sent_at")
    list_filter = ("resolved_at",)


@admin.register(MonitorWarning)
class MonitorWarningAdmin(admin.ModelAdmin):
    list_display = ("id", "monitor", "kind", "opened_at", "resolved_at", "observed_ms", "certificate_expires_at")
    list_filter = ("kind", "resolved_at")


@admin.register(NotificationEvent)
class NotificationEventAdmin(admin.ModelAdmin):
    list_display = ("incident", "warning", "event_type", "provider", "status", "attempts", "sent_at")
    list_filter = ("event_type", "provider", "status")
    readonly_fields = ("created_at", "attempted_at", "sent_at")


@admin.register(PushSubscription)
class PushSubscriptionAdmin(admin.ModelAdmin):
    list_display = ("id", "owner", "device_label", "active", "last_seen_at", "disabled_at")
    list_filter = ("active",)
    search_fields = ("owner__username", "device_label")
    readonly_fields = ("endpoint", "p256dh", "auth", "user_agent", "created_at", "updated_at")
