"""Who may manage notification devices: the same rule as every other page."""


def verified_user(request, user):
    """Used as KVN_NOTIFY["PERMISSION"]: logged in is not enough, the session must
    also have passed the second factor (django-otp)."""
    is_verified = getattr(user, "is_verified", None)
    return bool(is_verified and is_verified())
