from django.shortcuts import redirect
from django_otp import user_has_device
from two_factor.views import LoginView

from config.login_limits import LimitedAuthenticationForm


class MonitorLoginView(LoginView):
    """Send password-authenticated users without TOTP straight to enrollment.

    The password step uses LimitedAuthenticationForm, which locks a username
    after repeated wrong passwords.
    """

    form_list = (
        (LoginView.AUTH_STEP, LimitedAuthenticationForm),
        *LoginView.form_list[1:],
    )

    def done(self, form_list, **kwargs):
        response = super().done(form_list, **kwargs)
        user = self.get_user()
        if user and not user_has_device(user):
            self.request.session["next"] = self.get_success_url()
            return redirect("two_factor:setup")
        return response
