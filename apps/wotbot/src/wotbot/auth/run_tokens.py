"""Short-lived tokens with which code the agent runs reaches devices.

Code runs in the code executor's sandbox. Its ``wot`` client must not hold a
service credential: that would let any code operate every tenant's devices.
Instead each execution gets a token for the person the agent acts for, in the
current tenant, limited to reading and operating Things. The sandbox sends it
to this service's runtime routes (``/api/wot/runtime``), which check it like
any other credential. The token is revoked as soon as the execution returns,
and expires on its own shortly after the execution timeout.

Only the hash is stored. Tokens are not tenant-scoped rows: like sessions and
API keys they are resolved before any tenant is known.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta

from sqlalchemy import Boolean, DateTime, ForeignKey, Text, delete, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from wotbot.auth.actor import Actor
from wotbot.auth.models import User
from wotbot.catalog.sharing import manages_things
from wotbot.core.orm import Base
from wotbot.core.scopes import GROUP_ADMIN_SCOPE
from wotbot.core.time import utc_now

RUN_TOKEN_PREFIX = "wbr_"
# What code may do with a token, at most: read and operate Things. The last two are
# what shows it every Thing of the tenant, or of a group, to those who manage them.
RUN_TOKEN_SCOPES = frozenset({"things:read", "things:operate", "things:write", GROUP_ADMIN_SCOPE})
# Run tokens let executed code call devices and nothing else: they are refused
# everywhere but on these routes, whatever their scopes would allow there.
RUN_TOKEN_ROUTES = "/api/wot/runtime/"


class RunToken(Base):
    __tablename__ = "run_tokens"

    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        Text, ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    thing_manager: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    scopes: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    user_id: Mapped[str | None] = mapped_column(Text)
    api_key_id: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_run_token(session: Session, actor: Actor, tenant_id: str, *, ttl: timedelta) -> str:
    """A token for ``actor`` in ``tenant_id``, with their device rights only."""
    token = RUN_TOKEN_PREFIX + secrets.token_urlsafe(32)
    now = utc_now()
    session.execute(delete(RunToken).where(RunToken.expires_at <= now))
    session.add(
        RunToken(
            token_hash=_hash(token),
            tenant_id=tenant_id,
            thing_manager=manages_things(actor),
            scopes=sorted(actor.scopes & RUN_TOKEN_SCOPES),
            user_id=actor.user_id,
            api_key_id=actor.api_key_id,
            created_at=now,
            expires_at=now + ttl,
        )
    )
    session.flush()
    return token


def revoke_run_token(session: Session, token: str) -> None:
    session.execute(delete(RunToken).where(RunToken.token_hash == _hash(token)))


def resolve_run_token(session: Session, token: str) -> User | None:
    """The principal of a live run token, or None."""
    if not token.startswith(RUN_TOKEN_PREFIX):
        return None
    row = session.scalar(
        select(RunToken).where(RunToken.token_hash == _hash(token), RunToken.expires_at > utc_now())
    )
    if row is None:
        return None
    return User(
        user_id=f"run:{row.user_id or row.api_key_id or 'operator'}",
        scopes=list(row.scopes),
        thing_manager=row.thing_manager,
        auth_type="run_token",
        tenant_id=row.tenant_id,
        account_id=row.user_id,
        api_key_id=row.api_key_id,
    )


class RunTokens:
    """Issues and revokes run tokens in the service database."""

    def __init__(self, session_factory=None) -> None:
        self._session_factory = session_factory

    def _sessions(self):
        if self._session_factory is None:
            from wotbot.core.database import get_session_factory

            self._session_factory = get_session_factory()
        return self._session_factory()

    def issue(self, actor: Actor, tenant_id: str, *, ttl: timedelta) -> str:
        with self._sessions() as session:
            token = issue_run_token(session, actor, tenant_id, ttl=ttl)
            session.commit()
            return token

    def revoke(self, token: str) -> None:
        with self._sessions() as session:
            revoke_run_token(session, token)
            session.commit()
