from __future__ import annotations

from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import DateTime, Index, PrimaryKeyConstraint, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wotbot.core.orm import Base
from wotbot.tenants import TenantScoped


class SearchIndexChunk(TenantScoped, Base):
    __tablename__ = "search_index_chunks"
    # No vector index: see SearchVectorStore._query_similar_sync.
    __table_args__ = (
        # Chunks are named after their Thing, whose ID is unique per tenant.
        PrimaryKeyConstraint("tenant_id", "chunk_id", name="search_index_chunks_pkey"),
        Index("idx_search_index_chunks_thing_id", "thing_id"),
    )

    chunk_id: Mapped[str] = mapped_column(Text, nullable=False)
    thing_id: Mapped[str] = mapped_column(Text, nullable=False)
    page_content: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    embedding: Mapped[Any] = mapped_column(VECTOR(), nullable=False)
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
