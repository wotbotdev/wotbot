"""Who may see and use each Thing of a tenant.

Whoever manages Things (``THING_MANAGER_SCOPES``: may change or delete them or
their credentials) sees and operates every Thing of the
tenant. Everyone else sees a Thing only once an
admin shares it with them or with the whole tenant, at one of two levels:

* ``view``: see the Thing and read its live data;
* ``use``: also write its properties and invoke its actions through WoTBot,
  which applies the credentials stored for it without showing them.

Postgres enforces who sees what (migrations ``0012_multi_tenancy`` and
``0013_things_per_tenant``): the
policies on ``things``, the search index and credentials admit only Things
shared with the person in ``wotbot.user_id`` or with the tenant, unless
``wotbot.thing_access`` is ``all``. :func:`thing_access` decides those settings
for each transaction. Using a Thing cannot be enforced by a table policy, so
:func:`require_usable_thing` checks it before WoTBot forwards a write or an
action to the WoT runtime.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Identity,
    Index,
    Text,
    delete,
    or_,
    select,
    text,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from wotbot.core.orm import Base
from wotbot.core.scopes import THING_MANAGER_SCOPES
from wotbot.tenants.orm import TenantScoped

SHARE_LEVELS = ("view", "use")


class ThingShare(TenantScoped, Base):
    """One person, or the whole tenant (no user), may view or use one Thing."""

    __tablename__ = "thing_shares"
    __table_args__ = (
        CheckConstraint("level IN ('view', 'use')", name="ck_thing_shares_level"),
        # Same tenant as the Thing and the user, and gone with either of them.
        ForeignKeyConstraint(
            ["tenant_id", "thing_id"],
            ["things.tenant_id", "things.id"],
            ondelete="CASCADE",
            name="fk_thing_shares_thing",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_thing_shares_user",
        ),
        # One share per Thing and grantee, including one for the whole tenant.
        Index(
            "uq_thing_shares_grantee",
            "tenant_id",
            "thing_id",
            "user_id",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    thing_id: Mapped[str] = mapped_column(Text, nullable=False)
    # None shares the Thing with everyone in the tenant. Groups can later get
    # their own column next to this one.
    user_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    level: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


@dataclass(frozen=True)
class Share:
    user_id: str | None
    level: str


def manages_things(actor: object) -> bool:
    scopes = getattr(actor, "scopes", ())
    return getattr(actor, "thing_manager", False) or any(
        scope in scopes for scope in THING_MANAGER_SCOPES
    )


class ThingNotUsableError(PermissionError):
    """The Thing is shared with the caller for viewing only."""


def thing_access() -> tuple[str, str]:
    """The database settings for the current context: (``all`` | ``shared``, user id).

    Across all tenants, for internal services and for whoever manages Things,
    every Thing; otherwise the Things shared with the actor's user or the
    tenant. With nobody to act for, only Things shared with the whole tenant.
    """
    from wotbot.auth.actor import current_actor
    from wotbot.tenants.context import all_tenants_active

    if all_tenants_active():
        return "all", ""
    actor = current_actor()
    if actor is None:
        return "shared", ""
    return ("all" if actor.service or manages_things(actor) else "shared"), actor.user_id or ""


def describe_access(session: Session, thing_ids: Iterable[str]) -> dict[str, dict]:
    """What the caller may do with each (visible) Thing, for showing it.

    ``access`` is ``manage``, ``use`` or ``view``. Managers also get ``sharing``:
    the level shared with everyone in the tenant (or None) and how many people
    have a share of their own.
    """
    ids = list(thing_ids)
    if not ids:
        return {}
    mode, user_id = thing_access()
    rows = session.execute(
        select(ThingShare.thing_id, ThingShare.user_id, ThingShare.level).where(
            ThingShare.thing_id.in_(ids)
        )
    ).all()
    described: dict[str, dict] = {}
    for thing_id in ids:
        shares = [row for row in rows if row.thing_id == thing_id]
        if mode == "all":
            described[thing_id] = {
                "access": "manage",
                "sharing": {
                    "everyone": next((r.level for r in shares if r.user_id is None), None),
                    "people": sum(1 for r in shares if r.user_id is not None),
                },
            }
        else:
            levels = {r.level for r in shares if r.user_id is None or r.user_id == user_id}
            described[thing_id] = {"access": "use" if "use" in levels else "view"}
    return described


def caller_level(session: Session, thing_id: str) -> str | None:
    """``manage``, ``use`` or ``view`` for the current caller, or None if not visible."""
    from wotbot.catalog.models import Thing

    if session.scalar(select(Thing.id).where(Thing.id == thing_id)) is None:
        return None
    mode, user_id = thing_access()
    if mode == "all":
        return "manage"
    levels = set(
        session.scalars(
            select(ThingShare.level).where(
                ThingShare.thing_id == thing_id,
                or_(ThingShare.user_id.is_(None), ThingShare.user_id == (user_id or None)),
            )
        )
    )
    return "use" if "use" in levels else "view"


def require_usable_thing(thing_id: str) -> None:
    """Refuse to operate a Thing the caller may only view (or not see at all)."""
    from wotbot.core.database import get_session_factory
    from wotbot.tenants.visibility import ThingNotVisibleError

    with get_session_factory()() as session:
        level = caller_level(session, thing_id)
    if level is None:
        raise ThingNotVisibleError(f"Thing '{thing_id}' was not found")
    if level == "view":
        raise ThingNotUsableError(
            f"Thing '{thing_id}' is shared with the person you act for to view, not to "
            "use: they may read it but not write its properties or invoke its actions. "
            "Nothing was done. An administrator can share it with them for use."
        )


def list_shares(session: Session, thing_id: str) -> list[ThingShare]:
    return list(
        session.scalars(
            select(ThingShare)
            .where(ThingShare.thing_id == thing_id)
            .order_by(ThingShare.user_id.is_not(None), ThingShare.user_id)
        )
    )


def replace_shares(
    session: Session, thing_id: str, shares: Iterable[Share], *, created_by: str | None
) -> list[ThingShare]:
    """Make ``shares`` the Thing's complete list of shares (caller commits)."""
    from wotbot.catalog.models import Thing

    # Even an empty share list needs a stable row to serialize replacements.
    parent = session.scalar(select(Thing.id).where(Thing.id == thing_id).with_for_update())
    if parent is None:
        raise KeyError(thing_id)
    session.execute(delete(ThingShare).where(ThingShare.thing_id == thing_id))
    session.flush()
    session.add_all(
        ThingShare(
            thing_id=thing_id, user_id=share.user_id, level=share.level, created_by=created_by
        )
        for share in shares
    )
    session.flush()
    return list_shares(session, thing_id)
