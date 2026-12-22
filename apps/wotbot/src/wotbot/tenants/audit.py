"""Append-only administrative history. Keep IDs even after tenant deletion."""

from datetime import datetime
from uuid import uuid4

from fastapi import Request
from sqlalchemy import DateTime, Text, text
from sqlalchemy.orm import Mapped, Session, mapped_column

from wotbot.auth.models import User
from wotbot.core.orm import Base


class PlatformAudit(Base):
    __tablename__ = "platform_audit"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), index=True, server_default=text("now()")
    )
    actor: Mapped[str] = mapped_column(Text)
    tenant_id: Mapped[str | None] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    resource_id: Mapped[str | None] = mapped_column(Text)
    outcome: Mapped[str] = mapped_column(Text)
    request_id: Mapped[str] = mapped_column(Text)


def audit(
    session: Session,
    request: Request,
    user: User,
    action: str,
    tenant_id: str | None = None,
    resource_id: str | None = None,
    *,
    outcome: str = "success",
) -> None:
    if not hasattr(request.state, "audit_id"):
        request.state.audit_id = str(uuid4())
    actor = f"key/{user.api_key_id}" if user.api_key_id else f"user/{user.user_id}"
    session.add(
        PlatformAudit(
            id=str(uuid4()),
            actor=actor,
            tenant_id=tenant_id,
            resource_id=resource_id,
            action=action,
            outcome=outcome,
            request_id=request.state.audit_id,
        )
    )


def denied(request: Request, user: User, action: str) -> None:
    from wotbot.core.database import get_session_factory

    factory = getattr(request.app.state, "orm_session_factory", None) or get_session_factory()
    with factory() as session, session.begin():
        audit(
            session,
            request,
            user,
            action,
            request.path_params.get("tenant_id"),
            request.path_params.get("user_id") or request.path_params.get("key_id"),
            outcome="denied",
        )
