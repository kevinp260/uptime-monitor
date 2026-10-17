"""The alerts Uptime Monitor sends. kvn-notify finds this module at startup.

The text is built in ``monitoring.alerts`` (it depends on the incident or warning) and
passed in the context, so every type only names where each part goes.
"""

from kvn_notify import NotificationType, register

for key, urgency, description in (
    ("monitor.down", "high", "A monitored site is down"),
    ("monitor.recovered", "high", "A site that was down responds again"),
    ("monitor.warning", "normal", "A certificate is about to expire, or a site is slow"),
    ("monitor.warning_cleared", "normal", "A certificate was renewed, or a site is fast again"),
):
    register(
        NotificationType(
            key=key,
            channels=["push"],
            required=True,  # alerts cannot be switched off per user
            urgency=urgency,
            title="{title}",
            body="{body}",
            url="{url}",
            tag="{tag}",
            email_subject="{subject}",
            email_template="monitoring/email/alert",
            description=description,
        )
    )
