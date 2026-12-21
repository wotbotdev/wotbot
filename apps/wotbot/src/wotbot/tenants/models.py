"""Tenant registry and settings."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wotbot.core.orm import Base


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''")
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="active", server_default="active"
    )
    features: Mapped[dict[str, bool]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    reconcile_id: Mapped[str | None] = mapped_column(Text)
    oidc_provider: Mapped[str | None] = mapped_column(Text)
    # Who gets an account at their first sign-in (``users.claims.JoinRule``).
    # None: only invited people.
    join_rule: Mapped[dict[str, str] | None] = mapped_column(JSONB(none_as_null=True))
    inference_profile: Mapped[str | None] = mapped_column(Text)
    embedding_signature: Mapped[str | None] = mapped_column(Text)
    index_status: Mapped[str] = mapped_column(
        Text, nullable=False, default="ready", server_default="ready"
    )
    # Tenant guidance added to every user-facing agent prompt.
    prompt_extra: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''")
    )
    # White-label settings for the UI; the API validates them (see TenantBranding).
    branding: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


@dataclass(frozen=True)
class TenantRecord:
    id: str
    title: str
    description: str
    created_at: datetime
    updated_at: datetime
    prompt_extra: str = ""
    branding: dict[str, Any] = field(default_factory=dict)
    features: dict[str, bool] = field(default_factory=dict)
    status: str = "active"
    sync_pending: bool = False
    oidc_provider: str | None = None
    join_rule: dict[str, str] | None = None
    inference_profile: str | None = None
    index_status: str = "ready"
