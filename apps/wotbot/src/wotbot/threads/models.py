"""Thread metadata models."""

from __future__ import annotations

from enum import StrEnum

from sqlalchemy import CheckConstraint, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from wotbot.core.orm import Base
from wotbot.tenants.context import DEFAULT_TENANT_ID, current_tenant_id


class ThreadKind(StrEnum):
    # A conversation of an A2A or MCP caller. The only kind so far.
    A2A = "a2a"


class Thread(Base):
    """A conversation: its graph checkpoints, tasks, panels and reports hang off its ID."""

    __tablename__ = "threads"
    __table_args__ = (
        CheckConstraint("kind = 'a2a'", name="ck_threads_kind"),
        Index("idx_threads_updated_at", "updated_at", "created_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)
    title: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[str] = mapped_column(String, nullable=False)
    updated_at: Mapped[str] = mapped_column(String, nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False, default=ThreadKind.A2A.value)
    # The API key that owns this conversation.
    owner_api_key_id: Mapped[str | None] = mapped_column(String, index=True)
    tenant_id: Mapped[str] = mapped_column(
        String,
        ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
        default=current_tenant_id,
        server_default=DEFAULT_TENANT_ID,
        index=True,
    )
