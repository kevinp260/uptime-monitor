import os
import sys
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured


BASE_DIR = Path(__file__).resolve().parent.parent


def env_bool(name, default=False):
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def env_list(name, default=""):
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


DEBUG = env_bool("DEBUG", False)
TESTING = "test" in sys.argv
SECRET_KEY = os.getenv("SECRET_KEY")
if not SECRET_KEY:
    if DEBUG or TESTING:
        SECRET_KEY = "unsafe-development-only-key"
    else:
        raise ImproperlyConfigured("SECRET_KEY must be set when DEBUG is false")

ALLOWED_HOSTS = env_list("ALLOWED_HOSTS", "localhost,127.0.0.1" if DEBUG or TESTING else "")
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "config.admin.OTPAdminConfig",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_otp",
    "django_otp.plugins.otp_static",
    "django_otp.plugins.otp_totp",
    "two_factor",
    "monitoring",
    "kvn_notify",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django_otp.middleware.OTPMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    }
]
WSGI_APPLICATION = "config.wsgi.application"

postgres_password = os.getenv("POSTGRES_PASSWORD")
if postgres_password:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.getenv("POSTGRES_DB", "uptime_monitor"),
            "USER": os.getenv("POSTGRES_USER", "uptime_monitor"),
            "PASSWORD": postgres_password,
            "HOST": os.getenv("POSTGRES_HOST", "postgres"),
            "PORT": os.getenv("POSTGRES_PORT", "5432"),
            "CONN_MAX_AGE": 60,
            "CONN_HEALTH_CHECKS": True,
        }
    }
elif DEBUG or TESTING:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }
else:
    raise ImproperlyConfigured("POSTGRES_PASSWORD must be set when DEBUG is false")

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = os.getenv("TZ", "UTC")
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if TESTING
            else "whitenoise.storage.CompressedManifestStaticFilesStorage"
        )
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
# Shared by all gunicorn workers, so the login limits below count each attempt
# once (Django's default in-memory cache is per process). The table is created
# by migration monitoring.0010.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "uptime_cache",
    }
}

# Wrong-password limits on the login page (config/login_limits.py).
LOGIN_FAILURE_LIMIT = int(os.getenv("LOGIN_FAILURE_LIMIT", "5"))  # per username
LOGIN_FAILURE_LIMIT_ALL_USERS = int(os.getenv("LOGIN_FAILURE_LIMIT_ALL_USERS", "20"))
LOGIN_LOCKOUT_SECONDS = int(os.getenv("LOGIN_LOCKOUT_SECONDS", str(15 * 60)))

LOGIN_URL = "two_factor:login"
LOGIN_REDIRECT_URL = "monitoring:dashboard"
LOGOUT_REDIRECT_URL = "two_factor:login"
TWO_FACTOR_PATCH_ADMIN = False
TWO_FACTOR_TOTP_DIGITS = 6

# Long-lived authenticated PWA sessions remain revocable server-side and still
# require a verified OTP device. No separate "remember this browser" 2FA cookie
# is enabled.
SESSION_COOKIE_AGE = 60 * 60 * 24 * 90
SESSION_SAVE_EVERY_REQUEST = True
SESSION_EXPIRE_AT_BROWSER_CLOSE = False
SESSION_COOKIE_SAMESITE = "Lax"

SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
if not DEBUG and not TESTING:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", True)
    SECURE_HSTS_SECONDS = int(os.getenv("SECURE_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = env_bool("SECURE_HSTS_INCLUDE_SUBDOMAINS", True)
    SECURE_HSTS_PRELOAD = env_bool("SECURE_HSTS_PRELOAD", True)

ALLOW_PRIVATE_TARGETS = env_bool("ALLOW_PRIVATE_TARGETS", False)
CHECK_RESULT_RETENTION_DAYS = max(1, int(os.getenv("CHECK_RESULT_RETENTION_DAYS", "90")))

# Certificate expiry warnings: one alert when an HTTPS certificate is this close to expiring.
SSL_EXPIRY_WARNING_DAYS = max(1, int(os.getenv("SSL_EXPIRY_WARNING_DAYS", "14")))

# Slow-response warnings: the median of the last N healthy checks is compared with a
# threshold of max(FACTOR x 7-day median, 7-day p95, MIN_MS) unless a monitor sets its own.
SLOW_RESPONSE_WINDOW = max(3, int(os.getenv("SLOW_RESPONSE_WINDOW", "5")))
SLOW_RESPONSE_FACTOR = max(1.5, float(os.getenv("SLOW_RESPONSE_FACTOR", "3")))
SLOW_RESPONSE_MIN_MS = max(50, int(os.getenv("SLOW_RESPONSE_MIN_MS", "500")))

# Remote agents (the Go checker). The built-in Celery checker is shown as this location.
PRIMARY_LOCATION_NAME = os.getenv("PRIMARY_LOCATION_NAME", "Monitor server").strip() or "Monitor server"
AGENT_CONFIG_POLL_SECONDS = max(15, int(os.getenv("AGENT_CONFIG_POLL_SECONDS", "60")))
AGENT_MAX_BATCH = 500
AGENT_MAX_RESULT_AGE_SECONDS = 3600

# Content checks read at most this many bytes of a response body (only for monitors
# that configure a keyword or JSON check).
CONTENT_CHECK_MAX_BYTES = max(1024, min(1048576, int(os.getenv("CONTENT_CHECK_MAX_BYTES", "131072"))))

EMAIL_ENABLED = env_bool("EMAIL_ENABLED", False)
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = os.getenv("EMAIL_HOST", "")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", True)
EMAIL_USE_SSL = env_bool("EMAIL_USE_SSL", False)
if EMAIL_USE_TLS and EMAIL_USE_SSL:
    raise ImproperlyConfigured("EMAIL_USE_TLS and EMAIL_USE_SSL cannot both be true")
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
DEFAULT_FROM_EMAIL = os.getenv("EMAIL_FROM", EMAIL_HOST_USER or "uptime-monitor@localhost")
ALERT_EMAIL_TO = env_list("ALERT_EMAIL_TO")
EMAIL_TIMEOUT = int(os.getenv("EMAIL_TIMEOUT", "15"))

WEB_PUSH_ENABLED = env_bool("WEB_PUSH_ENABLED", False)
VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY", "").strip()
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "").strip()
VAPID_SUBJECT = os.getenv("VAPID_SUBJECT", "").strip()
WEB_PUSH_TIMEOUT = max(1, min(30, int(os.getenv("WEB_PUSH_TIMEOUT", "10"))))
# Public address, used for the "Open" button in alert emails. Defaults to the first
# CSRF trusted origin, which is the app's own address in a normal deployment.
SITE_URL = os.getenv("SITE_URL", "").strip() or (CSRF_TRUSTED_ORIGINS[0] if CSRF_TRUSTED_ORIGINS else "")
if WEB_PUSH_ENABLED and not all((VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY, VAPID_SUBJECT)):
    raise ImproperlyConfigured(
        "WEB_PUSH_ENABLED requires VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY, and VAPID_SUBJECT"
    )
if WEB_PUSH_ENABLED and not VAPID_SUBJECT.startswith(("mailto:", "https://")):
    raise ImproperlyConfigured("VAPID_SUBJECT must be a mailto: or HTTPS contact URI")

# Alerts are delivered by kvn-notify: push to every device that turned notifications
# on, and email to ALERT_EMAIL_TO only if no device accepts the push (monitoring.alerts).
KVN_NOTIFY = {
    "VAPID_PUBLIC_KEY": VAPID_PUBLIC_KEY,
    "VAPID_PRIVATE_KEY": VAPID_PRIVATE_KEY,
    "VAPID_SUBJECT": VAPID_SUBJECT,
    "ICON": "icons/uptime-192.png",
    "BADGE": "icons/uptime-badge-96.png",
    "SITE_URL": SITE_URL,
    "DISPATCH": "celery",
    "AUTH": "session",
    # Managing devices needs a verified second factor, like every other page.
    "PERMISSION": "monitoring.access.verified_user",
    "PUSH_TIMEOUT": WEB_PUSH_TIMEOUT,
    "EMAIL": {"FROM": DEFAULT_FROM_EMAIL, "BRAND_NAME": "Uptime Monitor"},
    # kvn-notify 1.0 removes a user's devices when their password changes; keep
    # them, as before the upgrade, so incident alerts don't silently stop.
    "REMOVE_DEVICES_ON_PASSWORD_CHANGE": False,
}

REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = None
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_SERIALIZER = "json"
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TIMEZONE = TIME_ZONE
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_BEAT_SCHEDULE = {
    "dispatch-due-monitors": {
        "task": "monitoring.tasks.dispatch_due_monitors",
        "schedule": 60.0,
    },
    # Sends alert retries, and anything queued while Redis was unreachable.
    "kvn-notify-sweep": {
        "task": "kvn_notify.process_due",
        "schedule": 60.0,
    },
    "kvn-notify-cleanup": {
        "task": "kvn_notify.cleanup",
        "schedule": 3600.0,
    },
    "cleanup-old-check-results": {
        "task": "monitoring.tasks.cleanup_old_check_results",
        "schedule": 86400.0,
    },
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{asctime} {levelname} {name} {message}",
            "style": "{",
        }
    },
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "verbose"}},
    "loggers": {
        "httpx": {"handlers": ["console"], "level": "WARNING", "propagate": False},
    },
    "root": {"handlers": ["console"], "level": os.getenv("LOG_LEVEL", "INFO")},
}
