from django import forms
from django.utils import timezone

from monitoring.models import Monitor
from monitoring.services.url_safety import UnsafeTargetError, validate_target_url


INTERVAL_CHOICES = [
    (60, "1 minute"),
    (120, "2 minutes"),
    (300, "5 minutes"),
    (600, "10 minutes"),
    (900, "15 minutes"),
    (1800, "30 minutes"),
    (3600, "60 minutes"),
]
TIMEOUT_CHOICES = [(3, "3 seconds"), (5, "5 seconds"), (10, "10 seconds"), (15, "15 seconds"), (30, "30 seconds"), (60, "60 seconds")]


class MonitorForm(forms.ModelForm):
    interval_seconds = forms.TypedChoiceField(choices=INTERVAL_CHOICES, coerce=int, label="Check interval")
    timeout_seconds = forms.TypedChoiceField(choices=TIMEOUT_CHOICES, coerce=int, label="Request timeout")

    class Meta:
        model = Monitor
        fields = [
            "name",
            "url",
            "enabled",
            "interval_seconds",
            "timeout_seconds",
            "failure_threshold",
            "recovery_threshold",
            "expected_status_min",
            "expected_status_max",
            "follow_redirects",
            "slow_alerts_enabled",
            "slow_threshold_ms",
            "keyword_present",
            "keyword_absent",
            "json_path",
            "json_expected",
            "widget_label",
        ]
        help_texts = {
            "failure_threshold": "Consecutive failed checks required before declaring DOWN.",
            "recovery_threshold": "Consecutive healthy checks required before recovery.",
            "expected_status_min": "Lowest accepted final HTTP status.",
            "expected_status_max": "Highest accepted final HTTP status.",
            "slow_threshold_ms": "Optional. Blank = automatic, based on this site's usual 7-day speed.",
            "keyword_present": "Fail the check if the page does not contain this text. Not case-sensitive. The page is read as raw HTML without running JavaScript, so on React/Vue/Angular apps without server-side rendering, use text from the page source (e.g. the title).",
            "keyword_absent": "Fail the check if the page contains this text, e.g. Maintenance. Not case-sensitive. Only the start of the page is searched (see above).",
            "json_path": "Dot-separated field in a JSON response, e.g. status, checks.database or items.0.state.",
            "json_expected": "Value the field must equal, e.g. ok, true or 200. Blank = the field must exist and not be null.",
            "widget_label": "Public: anyone who knows the address can read this name. Use something neutral, e.g. App 1. Blank = not on the widget.",
        }
        labels = {
            "slow_threshold_ms": "Slow alert threshold (ms)",
            "keyword_present": "Page must contain",
            "keyword_absent": "Page must not contain",
            "json_path": "JSON field",
            "json_expected": "Expected value",
            "widget_label": "Name on the widget",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._was_enabled = bool(self.instance.pk and self.instance.enabled)
        self._previous_url = self.instance.url if self.instance.pk else None
        self._previous_slow_alerts = bool(self.instance.pk and self.instance.slow_alerts_enabled)
        for field in self.fields.values():
            if not isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.setdefault("class", "field-control")
        self.fields["slow_threshold_ms"].widget.attrs.update({"placeholder": "Automatic", "step": 50})
        placeholders = {
            "keyword_present": "e.g. Sign in",
            "keyword_absent": "e.g. Maintenance",
            "json_path": "e.g. checks.database",
            "json_expected": "e.g. ok",
            "widget_label": "Not shown",
        }
        for name, placeholder in placeholders.items():
            self.fields[name].widget.attrs.update({"placeholder": placeholder, "autocomplete": "off", "spellcheck": "false"})

    def clean(self):
        cleaned = super().clean()
        for name in ("keyword_present", "keyword_absent", "json_path", "json_expected", "widget_label"):
            if isinstance(cleaned.get(name), str):
                cleaned[name] = cleaned[name].strip()
        return cleaned

    def clean_url(self):
        url = self.cleaned_data["url"]
        try:
            validate_target_url(url, resolve=False)
        except UnsafeTargetError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return url

    def save(self, commit=True):
        monitor = super().save(commit=False)
        if monitor.enabled and (not monitor.pk or not self._was_enabled):
            monitor.next_check_at = timezone.now()
        elif not monitor.enabled:
            monitor.next_check_at = None
            monitor.check_lock_until = None
            monitor.check_lock_token = None
        if commit:
            monitor.save()
            self.save_m2m()
            if self._was_enabled and not monitor.enabled:
                from monitoring.services.state_machine import stop_monitoring

                stop_monitoring(monitor.pk)
            if self._previous_url is not None:
                from monitoring.services.health_warnings import apply_settings_change

                apply_settings_change(
                    monitor,
                    url_changed=monitor.url != self._previous_url,
                    previous_slow_alerts_enabled=self._previous_slow_alerts,
                )
        return monitor
