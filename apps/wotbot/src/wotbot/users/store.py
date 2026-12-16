"""Users and login sessions in the database."""

from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from wotbot.core.time import utc_now
from wotbot.tenants.context import all_tenants_scope, current_tenant_id
from wotbot.users.models import UserAccount, UserRecord, UserSession, to_record

SESSION_TOKEN_PREFIX = "wbs_"
_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class UserConflictError(ValueError):
    """Another account already uses this email address."""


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
    from wotbot.core.config import get_settings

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


def create_session(session: Session, user_id: str, *, ttl: timedelta) -> tuple[str, datetime]:
    """Store a new session for ``user_id``; returns the bearer token and its expiry."""
    token = SESSION_TOKEN_PREFIX + secrets.token_urlsafe(32)
    now = utc_now()
    expires_at = now + ttl
    session.execute(delete(UserSession).where(UserSession.expires_at <= now))
    session.add(
        UserSession(
            id=str(uuid.uuid4()),
            token_hash=hash_session_token(token),
            user_id=user_id,
            created_at=now,
            expires_at=expires_at,
        )
    )
    session.flush()
    return token, expires_at


def resolve_session(session: Session, token: str) -> UserAccount | None:
    """The active user a live session token belongs to, in any tenant."""
    if not token.startswith(SESSION_TOKEN_PREFIX):
        return None
    with all_tenants_scope():
        account = session.scalar(
            select(UserAccount)
            .join(UserSession, UserSession.user_id == UserAccount.id)
            .where(
                UserSession.token_hash == hash_session_token(token),
                UserSession.expires_at > utc_now(),
            )
        )
    if account is None or not account.is_active:
        return None
    return account


def delete_session(session: Session, token: str) -> bool:
    result = session.execute(
        delete(UserSession).where(UserSession.token_hash == hash_session_token(token))
    )
    return bool(result.rowcount)


def get_account(session: Session, user_id: str) -> UserAccount | None:
    """A user in any tenant, for checks made before a tenant is bound."""
    with all_tenants_scope():
        return session.get(UserAccount, user_id)
