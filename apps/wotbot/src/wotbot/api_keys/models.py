from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wotbot.core.orm import Base
from wotbot.tenants.context import DEFAULT_TENANT_ID
from wotbot.tenants.models import Tenant  # noqa: F401  (FK target must be mapped)
from wotbot.users.models import UserAccount  # noqa: F401  (FK target must be mapped)


class ApiKey(Base):
    __tablename__ = "api_keys"
    __table_args__ = (Index("ix_api_keys_key_hash", "key_hash"),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    key_prefix: Mapped[str] = mapped_column(Text, nullable=False)
    key_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    scopes: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    user_id: Mapped[str] = mapped_column(Text, nullable=False)
    # Every request made with this key runs in this tenant. Deliberately not
    # TenantScoped: keys are looked up before any tenant is known.
    tenant_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("tenants.id", ondelete="RESTRICT", name="fk_api_keys_tenant_id"),
        nullable=False,
        default=DEFAULT_TENANT_ID,
        server_default=DEFAULT_TENANT_ID,
        index=True,
    )
    # The user who created the key, directly or through another of their keys.
    # The key stops working with the account and never exceeds its role.
    # NULL for keys made from configuration (the init admin key) and older keys.
    owner_user_id: Mapped[str | None] = mapped_column(
        Text,
        ForeignKey("users.id", ondelete="CASCADE", name="fk_api_keys_owner_user_id"),
        index=True,
    )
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
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )


@dataclass(frozen=True)
class ApiKeyRecord:
    id: str
    key_prefix: str
    name: str
    scopes: list[str]
    user_id: str
    created_at: datetime
    updated_at: datetime
    expires_at: datetime | None = None
    last_used_at: datetime | None = None
    is_active: bool = True
    tenant_id: str = DEFAULT_TENANT_ID


@dataclass(frozen=True)
class ApiKeyRow:
    id: str
    key_prefix: str
    key_hash: str
    name: str
    scopes: list[str]
    user_id: str
    created_at: datetime
    updated_at: datetime
    expires_at: datetime | None = None
    last_used_at: datetime | None = None
    is_active: bool = True
    tenant_id: str = DEFAULT_TENANT_ID
    owner_user_id: str | None = None
