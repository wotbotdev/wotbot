"""People who sign in, and their login sessions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from wotbot.core.orm import Base
from wotbot.tenants.models import Tenant  # noqa: F401  (FK target must be mapped)
from wotbot.tenants.orm import TenantScoped


class UserAccount(TenantScoped, Base):
    """An account with either a tenant role or a platform role.

    An admin creates the account with an email address; the first login with
    a verified matching email binds the OIDC identity (issuer and subject).
    Whoever meets the tenant's join rule gets an account at their first login.
    """

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('member', 'admin', 'platform_admin')", name="ck_users_role"),
        CheckConstraint(
            "(role='platform_admin') = (tenant_id IS NULL)", name="ck_users_membership"
        ),
        UniqueConstraint("tenant_id", "email", name="uq_users_tenant_email"),
        UniqueConstraint(
            "tenant_id", "oidc_issuer", "oidc_subject", name="uq_users_tenant_identity"
        ),
        Index(
            "uq_users_platform_email",
            "email",
            unique=True,
            postgresql_where=text("tenant_id IS NULL"),
        ),
        Index(
            "uq_users_platform_identity",
            "oidc_issuer",
            "oidc_subject",
            unique=True,
            postgresql_where=text("tenant_id IS NULL"),
        ),
        # Target of tenant-consistent foreign keys (thing_shares).
        UniqueConstraint("tenant_id", "id", name="uq_users_tenant_id_id"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    # Keep the tenant filter, but platform accounts explicitly store NULL here.
    tenant_id: Mapped[str | None] = mapped_column(  # type: ignore[assignment]
        Text,
        ForeignKey("tenants.id", ondelete="RESTRICT", name="fk_users_tenant_id"),
        nullable=True,
        index=True,
    )
    email: Mapped[str] = mapped_column(Text, nullable=False)
    oidc_provider: Mapped[str | None] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''")
    )
    role: Mapped[str] = mapped_column(Text, nullable=False)
    oidc_issuer: Mapped[str | None] = mapped_column(Text)
    oidc_subject: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    # Created by the join rule instead of an admin: signs in only while it is met.
    joined_automatically: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserSession(Base):
    """A signed-in browser. Only the hash of its bearer token is stored.

    Deliberately not tenant-scoped: sessions are resolved before any tenant is
    known, like API keys.
    """

    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    token_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    user_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("users.id", ondelete="CASCADE", name="fk_user_sessions_user_id"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    tenant_id: Mapped[str | None] = mapped_column(Text)
    provider_id: Mapped[str] = mapped_column(Text)
    provider_version: Mapped[str] = mapped_column(Text)
    ui_origin: Mapped[str] = mapped_column(Text)


class LoginAttempt(Base):
    """A sign-in in progress: the secrets that bind the provider's answer to it.

    Keyed by the hash of the ``state`` parameter, used once, and short-lived.
    """

    __tablename__ = "login_attempts"

    probe: Mapped[bool] = mapped_column(Boolean, default=False)
    state_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    nonce: Mapped[str] = mapped_column(Text, nullable=False)
    code_verifier: Mapped[str] = mapped_column(Text, nullable=False)
    return_to: Mapped[str] = mapped_column(Text, nullable=False, default="/")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    tenant_id: Mapped[str | None] = mapped_column(Text)
    provider_id: Mapped[str] = mapped_column(Text)
    provider_version: Mapped[str] = mapped_column(Text)
    ui_origin: Mapped[str] = mapped_column(Text)


@dataclass(frozen=True)
class UserRecord:
    id: str
    tenant_id: str | None
    email: str
    display_name: str
    role: str
    is_active: bool
    created_at: datetime
    updated_at: datetime
    last_login_at: datetime | None = None
    # False until the first login binds an OIDC identity.
    signed_in: bool = False
    joined_automatically: bool = False


def to_record(row: UserAccount) -> UserRecord:
    return UserRecord(
        id=row.id,
        tenant_id=row.tenant_id,
        email=row.email,
        display_name=row.display_name,
        role=row.role,
        is_active=row.is_active,
        created_at=row.created_at,
        updated_at=row.updated_at,
        last_login_at=row.last_login_at,
        signed_in=row.oidc_subject is not None,
        joined_automatically=row.joined_automatically,
    )
