from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wotbot.core.orm import Base
from wotbot.tenants.orm import TenantScoped


class VirtualRecordThing(TenantScoped, Base):
    """Catalog-backed Thing definition owned by a structured-record job."""

    __tablename__ = "virtual_record_things"
    __table_args__ = (PrimaryKeyConstraint("tenant_id", "id", name="virtual_record_things_pkey"),)

    id: Mapped[str] = mapped_column(Text, nullable=False)
    source_job_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    record_schema: Mapped[Any] = mapped_column(JSONB, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class VirtualRecord(TenantScoped, Base):
    """Stored structured data submitted by one completed job run."""

    __tablename__ = "virtual_records"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "thing_id"],
            ["virtual_record_things.tenant_id", "virtual_record_things.id"],
            ondelete="CASCADE",
            name="fk_virtual_records_thing",
        ),
        UniqueConstraint("tenant_id", "thing_id", "source_run_id", name="uq_virtual_records_run"),
        Index("idx_virtual_records_thing_recorded", "thing_id", "recorded_at"),
        Index("idx_virtual_records_source_run", "source_run_id"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    thing_id: Mapped[str] = mapped_column(Text, nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False)
    source_job_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_run_id: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    data: Mapped[Any] = mapped_column(JSONB, nullable=False)
    raw_input: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
