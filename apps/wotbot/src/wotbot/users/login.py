"""Sign-in: start and finish an OIDC login, and find the account it belongs to.

Accounts are never created for strangers. A login is matched, in order, to

1. the account already bound to this identity (issuer and subject),
2. an account an admin created for the login's verified email, which the
   login then binds, or
3. a tenant-independent platform admin account, if the verified email
   is in ``PLATFORM_ADMIN_EMAILS``.

``PLATFORM_ADMIN_EMAILS`` is authoritative: an unlisted platform admin loses
access. Changing this list never transfers existing tenant accounts.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from wotbot.core.settings import Settings
from wotbot.core.time import utc_now
from wotbot.tenants.context import all_tenants_scope, tenant_scope
from wotbot.users.roles import platform_admin_emails
from wotbot.users.models import LoginAttempt, UserAccount
from wotbot.users.oidc import OidcClient, new_secret
from wotbot.users.store import UserConflictError, create_session, create_user

LOGIN_ATTEMPT_TTL = timedelta(minutes=10)


class LoginError(RuntimeError):
    """The login cannot be completed; ``status`` is the HTTP status to answer with."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass(frozen=True)
class CompletedLogin:
    token: str
    expires_at: datetime
    return_to: str
    account: UserAccount


def _state_hash(state: str) -> str:
    return hashlib.sha256(state.encode("utf-8")).hexdigest()


def start_login(session: Session, client: OidcClient, *, return_to: str = "/") -> tuple[str, str]:
    """Record a new login attempt; returns the authorization URL and the state."""
    state, nonce, verifier = new_secret(), new_secret(), new_secret()
    url = client.authorization_url(state=state, nonce=nonce, verifier=verifier)
    now = utc_now()
    session.execute(delete(LoginAttempt).where(LoginAttempt.expires_at <= now))
    session.add(
        LoginAttempt(
            state_hash=_state_hash(state),
            nonce=nonce,
            code_verifier=verifier,
            return_to=return_to,
            expires_at=now + LOGIN_ATTEMPT_TTL,
        )
    )
    session.commit()
    return url, state


def finish_login(
    session: Session, client: OidcClient, settings: Settings, *, code: str, state: str
) -> CompletedLogin:
    attempt = session.scalar(
        delete(LoginAttempt)
        .where(LoginAttempt.state_hash == _state_hash(state))
        .returning(LoginAttempt)
    )
    session.commit()  # used once, even if the rest fails
    if attempt is None or attempt.expires_at <= utc_now():
        raise LoginError(400, "This sign-in has expired or was already used. Please sign in again.")

    id_token = client.exchange_code(code, attempt.code_verifier)
    claims = client.verify_id_token(id_token, nonce=attempt.nonce)
    account = match_account(
        session, claims, platform_admin_emails(settings), trust_email=settings.oidc_trust_email
    )
    if account is None:
        raise LoginError(
            403, "There is no account for this login. Ask an administrator to add you."
        )
    from wotbot.tenants.models import Tenant

    if account.tenant_id is not None:
        tenant = session.get(Tenant, account.tenant_id)
        if tenant is None or tenant.status != "active":
            raise LoginError(403, "This tenant is suspended.")
    if not account.is_active:
        raise LoginError(403, "This account is deactivated.")
    with tenant_scope(account.tenant_id) if account.tenant_id else all_tenants_scope():
        account.last_login_at = utc_now()
        token, expires_at = create_session(
            session, account.id, ttl=timedelta(hours=settings.session_ttl_hours)
        )
        session.commit()
    return CompletedLogin(token, expires_at, attempt.return_to, account)


def match_account(
    session: Session,
    claims: dict[str, Any],
    platform_admins: frozenset[str],
    *,
    trust_email: bool = False,
) -> UserAccount | None:
    issuer, subject = claims["iss"], claims["sub"]
    email = str(claims.get("email") or "").strip().lower()
    verified = claims.get("email_verified") is True or trust_email
    verified_email = email if email and verified else None
    name = str(claims.get("name") or claims.get("preferred_username") or "").strip()

    with all_tenants_scope():
        account = session.scalar(
            select(UserAccount).where(
                UserAccount.oidc_issuer == issuer, UserAccount.oidc_subject == subject
            )
        )
        if account is None and verified_email:
            account = session.scalar(
                select(UserAccount).where(
                    UserAccount.email == verified_email, UserAccount.oidc_subject.is_(None)
                )
            )
            if account is not None:
                account.oidc_issuer, account.oidc_subject = issuer, subject

        if account is None and verified_email in platform_admins:
            try:
                account = create_user(
                    session, email=verified_email, role="platform_admin", display_name=name
                )
            except UserConflictError:  # the address is bound to another identity
                return None
            account.oidc_issuer, account.oidc_subject = issuer, subject
        if account is None:
            return None

        # By the stored address, which was verified when the identity was bound,
        # so a login without an email claim does not demote anyone.
        # Do not silently transfer an existing tenant identity or its resources.
        if (account.email in platform_admins) != (account.role == "platform_admin"):
            return None
        if not account.display_name and name:
            account.display_name = name
        account.updated_at = utc_now()
        session.flush()
    return account
