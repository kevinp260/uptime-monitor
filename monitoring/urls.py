from django.urls import path

from . import views


app_name = "monitoring"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("monitors/add/", views.monitor_create, name="monitor_create"),
    path("monitors/<int:pk>/", views.monitor_detail, name="monitor_detail"),
    path("monitors/<int:pk>/edit/", views.monitor_edit, name="monitor_edit"),
    path("monitors/<int:pk>/delete/", views.monitor_delete, name="monitor_delete"),
    path("monitors/<int:pk>/toggle/", views.monitor_toggle, name="monitor_toggle"),
    path("monitors/<int:pk>/check/", views.monitor_check_now, name="monitor_check_now"),
    path("monitors/<int:pk>/checks/", views.check_history, name="check_history"),
    path("incidents/", views.incident_history, name="incident_history"),
    path("notifications/", views.notification_settings, name="notification_settings"),
    path(
        "notifications/subscriptions/",
        views.push_subscription_create,
        name="push_subscription_create",
    ),
    path(
        "notifications/subscriptions/remove/",
        views.push_subscription_delete,
        name="push_subscription_delete",
    ),
    path("notifications/test/", views.push_notification_test, name="push_notification_test"),
]
