from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    PrimaryKeyConstraint,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wotbot.core.orm import Base
from wotbot.tenants import DEFAULT_TENANT_ID, TenantScoped

ThingDocument = dict[str, Any]


class ThingConflictError(RuntimeError):
    """Raised when a Thing document conflicts with an existing catalog record."""


class Thing(TenantScoped, Base):
    __tablename__ = "things"
    __table_args__ = (
        # Several tenants may have a Thing with the same ID.
        PrimaryKeyConstraint("tenant_id", "id", name="things_pkey"),
        CheckConstraint(
            "(origin_kind = 'manual' "
            "AND origin_provider IS NULL AND origin_external_id IS NULL "
            "AND origin_source_id IS NULL) OR "
            "(origin_kind = 'discovery' AND origin_provider IS NOT NULL "
            "AND origin_external_id IS NOT NULL AND origin_source_id IS NOT NULL)",
            name="ck_things_origin_shape",
        ),
        Index(
            "uq_things_discovery_resource_origin",
            "origin_source_id",
            "origin_provider",
            "origin_external_id",
            unique=True,
            postgresql_where=text("origin_kind = 'discovery'"),
        ),
        # Things outlive their group. They are then the tenant's admins' alone.
        ForeignKeyConstraint(
            ["tenant_id", "group_id"],
            ["user_groups.tenant_id", "user_groups.id"],
            ondelete="SET NULL (group_id)",
            name="fk_things_group",
        ),
        Index("ix_things_group_id", "tenant_id", "group_id"),
    )

    id: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tags: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    origin_kind: Mapped[str] = mapped_column(Text, nullable=False, default="manual")
    origin_provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    origin_external_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    origin_source_id: Mapped[str | None] = mapped_column(
        Text,
        ForeignKey("discovery_sources.id", ondelete="RESTRICT"),
        nullable=True,
    )
    # The group whose admins manage the Thing besides those of the tenant. Not who
    # sees it: that takes a share (``catalog.sharing``).
    group_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    document: Mapped[ThingDocument] = mapped_column(JSONB, nullable=False)
    document_hash: Mapped[str] = mapped_column(Text, nullable=False)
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


@dataclass(frozen=True)
class ThingRecord:
    id: str
    title: str
    description: str
    tags: list[str]
    origin_kind: str
    origin_provider: str | None
    origin_external_id: str | None
    origin_source_id: str | None
    document: ThingDocument
    document_hash: str
    tenant_id: str = DEFAULT_TENANT_ID
    group_id: str | None = None
