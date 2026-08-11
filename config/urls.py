from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from monitoring.views import healthz, pwa_manifest, pwa_offline, service_worker


urlpatterns = [
    path("healthz", healthz, name="healthz"),
    path("manifest.webmanifest", pwa_manifest, name="pwa_manifest"),
    path("service-worker.js", service_worker, name="service_worker"),
    path("offline/", pwa_offline, name="pwa_offline"),
    path("admin/", admin.site.urls),
    path("login/", auth_views.LoginView.as_view(template_name="registration/login.html"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", include("monitoring.urls")),
]
