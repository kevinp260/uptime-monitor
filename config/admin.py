from django.contrib.admin.apps import AdminConfig


class OTPAdminConfig(AdminConfig):
    """Use Django's normal admin with an additional verified-OTP gate."""

    default_site = "two_factor.admin.AdminSiteOTPRequired"
