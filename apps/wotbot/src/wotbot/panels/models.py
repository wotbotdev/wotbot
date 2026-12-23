from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wotbot.core.orm import Base
from wotbot.tenants.orm import TenantScoped

PanelCapabilities = list[dict[str, Any]]


class Panel(TenantScoped, Base):
    """A saved generative WoT mini-interface.

    Stores the agent's raw body markup (re-wrapped at render time so the latest
    bridge/CSP applies) plus the capability allowlist the UI enforces.
    ``source_thread_id`` records provenance. Deleting a conversation leaves the
    saved panel intact.
    """

    __tablename__ = "panels"
    __table_args__ = (Index("idx_panels_owner_user", "owner_user_id"),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    title: Mapped[str] = mapped_column(Text, nullable=False, default="")
    html: Mapped[str] = mapped_column(Text, nullable=False)
    capabilities: Mapped[PanelCapabilities] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
    )
    data: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False, default=dict)
    source_thread_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Who made the panel (see panels/access.py). Plain IDs:
    # when the user or key is gone, the panel stays for admins.
    owner_user_id: Mapped[str | None] = mapped_column(Text)
    owner_api_key_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class PanelVersion(TenantScoped, Base):
    """Immutable saved state for a panel."""

    __tablename__ = "panel_versions"
    __table_args__ = (
        UniqueConstraint("panel_id", "version", name="uq_panel_versions_panel_version"),
        Index("ix_panel_versions_panel_id_created_at", "panel_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    panel_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("panels.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    version_number: Mapped[int] = mapped_column("version", Integer, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False, default="manual")
    title: Mapped[str] = mapped_column(Text, nullable=False, default="")
    html: Mapped[str] = mapped_column(Text, nullable=False)
    capabilities: Mapped[PanelCapabilities] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
    )
    data: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class PanelShare(TenantScoped, Base):
    """One person, one group, or the whole tenant (neither) may open one panel.

    See ``panels/access.py`` for what they may then do.
    """

    __tablename__ = "panel_shares"
    __table_args__ = (
        CheckConstraint("level IN ('view', 'use')", name="ck_panel_shares_level"),
        CheckConstraint("user_id IS NULL OR group_id IS NULL", name="ck_panel_shares_grantee"),
        # Gone with the person or group. Never SET NULL: a share that lost its
        # grantee would be for everyone.
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_panel_shares_user",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "group_id"],
            ["user_groups.tenant_id", "user_groups.id"],
            ondelete="CASCADE",
            name="fk_panel_shares_group",
        ),
        # One share per panel and grantee, including one for the whole tenant.
        Index(
            "uq_panel_shares_grantee",
            "panel_id",
            "user_id",
            "group_id",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    panel_id: Mapped[str] = mapped_column(
        Text, ForeignKey("panels.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str | None] = mapped_column(Text)
    group_id: Mapped[str | None] = mapped_column(Text)
    level: Mapped[str] = mapped_column(Text, nullable=False)
    # What the panel may do for these people without Thing access of their own: the
    # capabilities it had when the share was made. NULL: they need their own.
    capabilities: Mapped[PanelCapabilities | None] = mapped_column(JSONB(none_as_null=True))
    created_by: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class PanelData(TenantScoped, Base):
    """Immutable JSON bytes; only references and metadata enter agent messages.

    Unpinned snapshots expire with their source export. Pinning retains them
    until no saved panel/version references them. They share panel access scopes.
    """

    __tablename__ = "panel_data"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    artifact_id: Mapped[str] = mapped_column(Text, nullable=False)
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    mime_type: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, deferred=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class PanelValidationReport(TenantScoped, Base):
    """Bounded evidence; image bytes are stored separately from report/tool JSON."""

    __tablename__ = "panel_validation_reports"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    thread_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("threads.id", ondelete="CASCADE"), nullable=True
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    document_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    report: Mapped[dict] = mapped_column(JSONB, nullable=False)
    screenshot: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    narrow_screenshot: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True, deferred=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
