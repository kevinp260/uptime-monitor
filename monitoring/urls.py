from django.urls import path

from . import api, views


app_name = "monitoring"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("monitors/add/", views.monitor_create, name="monitor_create"),
    path("monitors/<int:pk>/", views.monitor_detail, name="monitor_detail"),
    path("monitors/<int:pk>/edit/", views.monitor_edit, name="monitor_edit"),
    path("monitors/<int:pk>/delete/", views.monitor_delete, name="monitor_delete"),
    path("monitors/<int:pk>/toggle/", views.monitor_toggle, name="monitor_toggle"),
    path("monitors/<int:pk>/check/", views.monitor_check_now, name="monitor_check_now"),
    path("monitors/<int:pk>/check/status/", views.monitor_check_status, name="monitor_check_status"),
    path("monitors/<int:pk>/checks/", views.check_history, name="check_history"),
    path("incidents/", views.incident_history, name="incident_history"),
    path("notifications/", views.notification_settings, name="notification_settings"),
    path("agents/", views.agent_list, name="agent_list"),
    path("agents/<int:pk>/toggle/", views.agent_toggle, name="agent_toggle"),
    path("agents/<int:pk>/rotate/", views.agent_rotate, name="agent_rotate"),
    path("agents/<int:pk>/delete/", views.agent_delete, name="agent_delete"),
    path("api/widget-status", views.widget_status, name="widget_status"),
    path("api/agent/v1/config", api.agent_config, name="agent_api_config"),
    path("api/agent/v1/results", api.agent_results, name="agent_api_results"),
]
