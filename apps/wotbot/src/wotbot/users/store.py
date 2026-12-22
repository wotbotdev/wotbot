"""Users and login sessions in the database."""

from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from wotbot.core.time import utc_now
from wotbot.core.config import get_settings
from wotbot.tenants.models import Tenant
from wotbot.tenants.routing import BrowserRoute
from wotbot.users.providers import registry, provider_version
from wotbot.tenants.context import all_tenants_scope, current_tenant_id
from wotbot.users.models import UserAccount, UserRecord, UserSession, to_record
from wotbot.users.sealing import seal

SESSION_TOKEN_PREFIX = "wbs_"
# While someone works, the provider is asked this often whether they still may.
CHECK_EVERY = timedelta(minutes=10)
_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class UserConflictError(ValueError):
    """Another account already uses this email address in this tenant."""


def normalize_email(value: str) -> str:
    email = value.strip().lower()
    if len(email) > 320 or not _EMAIL_PATTERN.match(email):
        raise ValueError("Invalid email address")
    return email


# -- users (in the active tenant unless stated otherwise) -------------------------


def list_users(session: Session) -> list[UserRecord]:
    rows = session.scalars(select(UserAccount).order_by(UserAccount.email))
    return [to_record(row) for row in rows]


def get_user(session: Session, user_id: str) -> UserAccount | None:
    return session.scalar(select(UserAccount).where(UserAccount.id == user_id))


def create_user(session: Session, *, email: str, role: str, display_name: str = "") -> UserAccount:
    from wotbot.users.roles import platform_admin_emails

    email = normalize_email(email)
    if role != "platform_admin" and email in platform_admin_emails(get_settings()):
        raise UserConflictError("This email is reserved for platform administration")
    if role == "platform_admin":
        with all_tenants_scope():
            return _insert_user(session, email, role, display_name, None)
    return _insert_user(session, email, role, display_name, current_tenant_id())


def _insert_user(session, email, role, display_name, tenant_id):
    now = utc_now()
    row = UserAccount(
        tenant_id=tenant_id,
        id=str(uuid.uuid4()),
        email=normalize_email(email),
        role=role,
        display_name=display_name.strip(),
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise UserConflictError(f"A user with the email {row.email} already exists") from exc
    return row


def delete_sessions_for(session: Session, user_id: str) -> None:
    session.execute(delete(UserSession).where(UserSession.user_id == user_id))


# -- sessions ---------------------------------------------------------------------


def hash_session_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def reset_identity(session: Session, account: UserAccount) -> None:
    account.oidc_provider = account.oidc_issuer = account.oidc_subject = None
    # Another provider's clock may differ.
    account.login_claims_issued_at = None
    account.updated_at = utc_now()
    delete_sessions_for(session, account.id)
    # First binding checks updated_at to reject attempts started before approval.


def _binding(session: Session, account: UserAccount) -> tuple[str, str] | None:
    settings = get_settings()
    if not settings.sign_in_enabled:
        return ("development", "development")
    name = settings.wotbot_platform_oidc_provider
    if account.tenant_id:
        tenant = session.get(Tenant, account.tenant_id)
        if not tenant or not tenant.oidc_provider:
            return None
        name = tenant.oidc_provider
    client = registry().get(name)
    return (name, provider_version(client)) if client else None


def create_session(
    session: Session,
    user_id: str,
    *,
    ttl: timedelta,
    ui_origin: str | None = None,
    refresh_token: str | None = None,
) -> tuple[str, datetime]:
    """Store a new session for ``user_id``; returns the bearer token and its expiry."""
    account = get_account(session, user_id)
    binding = _binding(session, account) if account else None
    if account is None or not binding:
        raise ValueError("No account or assigned provider")
    token = SESSION_TOKEN_PREFIX + secrets.token_urlsafe(32)
    session_id = str(uuid.uuid4())
    now = utc_now()
    expires_at = now + ttl
    checks: dict[str, Any] = {}
    if refresh_token:
        checks = {
            "refresh_token": seal(refresh_token, session_token=token, session_id=session_id),
            "checked_at": now,
            "next_check_at": now + CHECK_EVERY,
        }
    session.execute(delete(UserSession).where(UserSession.expires_at <= now))
    session.add(
        UserSession(
            id=session_id,
            token_hash=hash_session_token(token),
            tenant_id=account.tenant_id,
            provider_id=binding[0],
            provider_version=binding[1],
            ui_origin=ui_origin or get_settings().public_ui_origin.rstrip("/"),
            user_id=user_id,
            created_at=now,
            expires_at=expires_at,
            **checks,
        )
    )
    session.flush()
    return token, expires_at


def resolve_session(
    session: Session, token: str, *, route: BrowserRoute | None = None
) -> tuple[UserAccount, UserSession] | None:
    """The active user a live session token belongs to, in any tenant.

    It does not say whether the provider still confirms the login: see
    ``users.session_checks``.
    """
    if not token.startswith(SESSION_TOKEN_PREFIX):
        return None
    with all_tenants_scope():
        pair = session.execute(
            select(UserAccount, UserSession)
            .join(UserSession, UserSession.user_id == UserAccount.id)
            .where(
                UserSession.token_hash == hash_session_token(token),
                UserSession.expires_at > utc_now(),
            )
        ).one_or_none()
    if not pair:
        return None
    account, stored = pair
    route = route or BrowserRoute(get_settings().public_ui_origin.rstrip("/"))
    if (
        stored.ui_origin != route.origin
        or not route.permits(stored.tenant_id)
        or not account.is_active
        or stored.tenant_id != account.tenant_id
        or _binding(session, account) != (stored.provider_id, stored.provider_version)
    ):
        return None
    return account, stored


def delete_session(session: Session, token: str) -> bool:
    removed = session.scalar(
        delete(UserSession)
        .where(UserSession.token_hash == hash_session_token(token))
        .returning(UserSession.id)
    )
    return removed is not None


def get_account(session: Session, user_id: str) -> UserAccount | None:
    """A user in any tenant, for checks made before a tenant is bound."""
    with all_tenants_scope():
        return session.get(UserAccount, user_id)
