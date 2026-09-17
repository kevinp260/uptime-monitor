from django.shortcuts import redirect
from django_otp import user_has_device
from two_factor.views import LoginView


class MonitorLoginView(LoginView):
    """Send password-authenticated users without TOTP straight to enrollment."""

    def done(self, form_list, **kwargs):
        response = super().done(form_list, **kwargs)
        user = self.get_user()
        if user and not user_has_device(user):
            self.request.session["next"] = self.get_success_url()
            return redirect("two_factor:setup")
        return response
