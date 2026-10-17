from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from django.views.generic import RedirectView
from django_otp.decorators import otp_required
from two_factor.urls import urlpatterns as two_factor_urlpatterns
from two_factor.views import ProfileView

from config.auth_views import MonitorLoginView
from monitoring.views import healthz, pwa_manifest, pwa_offline, service_worker


two_factor_patterns, two_factor_app_name = two_factor_urlpatterns
two_factor_patterns = [
    path("account/login/", MonitorLoginView.as_view(), name="login"),
    *two_factor_patterns[1:5],
    path("account/two_factor/", otp_required(ProfileView.as_view()), name="profile"),
    *two_factor_patterns[6:],
]

urlpatterns = [
    path("healthz", healthz, name="healthz"),
    path("manifest.webmanifest", pwa_manifest, name="pwa_manifest"),
    path("service-worker.js", service_worker, name="service_worker"),
    path("offline/", pwa_offline, name="pwa_offline"),
    # Device subscriptions and test pushes (kvn-notify), behind login + 2FA.
    path("notify/", include("kvn_notify.urls")),
    path("admin/", admin.site.urls),
    path("login/", RedirectView.as_view(pattern_name="two_factor:login", permanent=False), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", include((two_factor_patterns, two_factor_app_name), namespace="two_factor")),
    path("", include("monitoring.urls")),
]
