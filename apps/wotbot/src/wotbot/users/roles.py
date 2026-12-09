"""The role an account has now.

``PLATFORM_ADMIN_EMAILS`` is authoritative. A platform admin no longer listed
there is a member from that moment on, for their sessions and for the API keys
they own, not only from their next sign-in.
"""

from __future__ import annotations

from wotbot.core.settings import Settings


def platform_admin_emails(settings: Settings) -> frozenset[str]:
    return frozenset(
        email.strip().lower()
        for email in settings.platform_admin_emails.split(",")
        if email.strip()
    )


def current_role(account, settings: Settings | None = None) -> str:
    if account.role != "platform_admin":
        return account.role
    if settings is None:
        from wotbot.core.config import get_settings

        settings = get_settings()
    listed = platform_admin_emails(settings)
    return account.role if (account.email or "").lower() in listed else "member"
