"""Registry of tenants: one isolated use case each."""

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
    # Use-case guidance added to every user-facing agent prompt in this tenant.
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
