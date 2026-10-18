"""Limit wrong passwords on the login page.

The password step of the two-factor login had no limit (django-otp already
throttles the 6-digit code step). After LOGIN_FAILURE_LIMIT wrong passwords for
one username within LOGIN_LOCKOUT_SECONDS, that username is locked until the
window ends -- even the right password is refused, so guessing gains nothing.
A wider limit across all usernames stops someone cycling through names.

Counting is per username, not per IP: the app is only reachable through
Tailscale and nginx, so every request arrives from 127.0.0.1 anyway.
Counters live in the shared database cache (settings.CACHES), so all gunicorn
workers see the same numbers. The Django admin uses this same login page.
"""

import logging
import time

from django import forms
from django.conf import settings
from django.contrib.auth.forms import AuthenticationForm
from django.core.cache import cache

logger = logging.getLogger("monitoring.auth")

TOO_MANY_ATTEMPTS = (
    "Too many failed sign-in attempts. For your security, sign-in is paused for this account. "
    "Try again in {minutes} minutes."
)


def _limits():
    return (
        settings.LOGIN_FAILURE_LIMIT,
        settings.LOGIN_FAILURE_LIMIT_ALL_USERS,
        settings.LOGIN_LOCKOUT_SECONDS,
    )


def _user_key(username):
    return f"login-failures:user:{(username or '').strip().lower()}"


ALL_USERS_KEY = "login-failures:all"


def _count(key):
    entry = cache.get(key)
    return entry["count"] if entry and entry["until"] > time.time() else 0


def _record_failure(key, window):
    """Count one failure in a fixed window that starts at the first failure.

    The expiry is stored with the count because cache.incr() on the database
    cache would reset it to the default timeout.
    """
    now = time.time()
    entry = cache.get(key)
    if not entry or entry["until"] <= now:
        entry = {"count": 0, "until": now + window}
    entry["count"] += 1
    cache.set(key, entry, max(1, round(entry["until"] - now)))
    return entry["count"]


class LimitedAuthenticationForm(AuthenticationForm):
    def clean(self):
        per_user, all_users, window = _limits()
        username = self.cleaned_data.get("username")
        user_key = _user_key(username)
        if username and (_count(user_key) >= per_user or _count(ALL_USERS_KEY) >= all_users):
            raise forms.ValidationError(
                TOO_MANY_ATTEMPTS.format(minutes=max(1, window // 60)), code="too_many_attempts"
            )
        try:
            return super().clean()
        except forms.ValidationError as exc:
            if username and getattr(exc, "code", None) == "invalid_login":
                failures = _record_failure(user_key, window)
                _record_failure(ALL_USERS_KEY, window)
                if failures == per_user:
                    logger.warning("login locked after %s wrong passwords username=%s", failures, username)
            raise
