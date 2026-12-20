"""Who may see and use each Thing of a tenant.

Whoever manages Things (``THING_MANAGER_SCOPES``: may change or delete them or
their credentials) sees and operates every Thing of the
tenant. Everyone else sees a Thing only once an
admin shares it with them, with a group they are in or with the whole tenant, at
one of two levels:

* ``view``: see the Thing and read its live data;
* ``use``: also write its properties and invoke its actions through WoTBot,
  which applies the credentials stored for it without showing them.

Postgres enforces who sees what (migrations ``0012_multi_tenancy`` to
``0014_groups``): the
policies on ``things``, the search index and credentials admit only Things
shared with the person in ``wotbot.user_id``, with a group of theirs or with the
tenant, unless ``wotbot.thing_access`` is ``all``. :func:`thing_access` decides those settings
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
    and_,
    delete,
    or_,
    select,
    text,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from wotbot.core.orm import Base
from wotbot.core.scopes import THING_MANAGER_SCOPES
from wotbot.tenants.orm import TenantScoped
from wotbot.users.groups import GroupMember

SHARE_LEVELS = ("view", "use")


class ThingShare(TenantScoped, Base):
    """One person, one group, or the whole tenant (neither) may view or use one Thing."""

    __tablename__ = "thing_shares"
    __table_args__ = (
        CheckConstraint("level IN ('view', 'use')", name="ck_thing_shares_level"),
        CheckConstraint("user_id IS NULL OR group_id IS NULL", name="ck_thing_shares_grantee"),
        # Same tenant as the Thing and the grantee, and gone with either of them.
        # Never SET NULL: a share that lost its grantee would be for everyone.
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
        ForeignKeyConstraint(
            ["tenant_id", "group_id"],
            ["user_groups.tenant_id", "user_groups.id"],
            ondelete="CASCADE",
            name="fk_thing_shares_group",
        ),
        # One share per Thing and grantee, including one for the whole tenant.
        Index(
            "uq_thing_shares_grantee",
            "tenant_id",
            "thing_id",
            "user_id",
            "group_id",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    thing_id: Mapped[str] = mapped_column(Text, nullable=False)
    # Neither a user nor a group: shared with everyone in the tenant.
    user_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    group_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    level: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


@dataclass(frozen=True)
class Share:
    user_id: str | None
    level: str
    group_id: str | None = None


_FOR_EVERYONE = and_(ThingShare.user_id.is_(None), ThingShare.group_id.is_(None))


def _for_person(user_id: str):
    """The shares that concern one person (or, with no ID, just anyone)."""
    if not user_id:
        return _FOR_EVERYONE
    groups = select(GroupMember.group_id).where(GroupMember.user_id == user_id)
    return or_(_FOR_EVERYONE, ThingShare.user_id == user_id, ThingShare.group_id.in_(groups))


def manages_things(actor: object) -> bool:
    scopes = getattr(actor, "scopes", ())
    return any(scope in scopes for scope in THING_MANAGER_SCOPES)


class ThingNotUsableError(PermissionError):
    """The Thing is shared with the caller for viewing only."""


def thing_access() -> tuple[str, str]:
    """The database settings for the current context: (``all`` | ``shared``, user id).

    Across all tenants, for internal services and for whoever manages Things,
    every Thing; otherwise the Things shared with the actor's user, a group of
    theirs or the tenant. With nobody to act for, only Things shared with the whole tenant.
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
    the level shared with everyone in the tenant (or None) and how many groups
    and people have a share of their own.
    """
    ids = list(thing_ids)
    if not ids:
        return {}
    mode, user_id = thing_access()
    query = select(
        ThingShare.thing_id, ThingShare.user_id, ThingShare.group_id, ThingShare.level
    ).where(ThingShare.thing_id.in_(ids))
    if mode != "all":
        query = query.where(_for_person(user_id))
    rows = session.execute(query).all()
    described: dict[str, dict] = {}
    for thing_id in ids:
        shares = [row for row in rows if row.thing_id == thing_id]
        if mode == "all":
            described[thing_id] = {
                "access": "manage",
                "sharing": {
                    "everyone": next(
                        (r.level for r in shares if r.user_id is None and r.group_id is None),
                        None,
                    ),
                    "groups": sum(1 for r in shares if r.group_id is not None),
                    "people": sum(1 for r in shares if r.user_id is not None),
                },
            }
        else:
            levels = {r.level for r in shares}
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
            select(ThingShare.level).where(ThingShare.thing_id == thing_id, _for_person(user_id))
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
            .order_by(
                ThingShare.user_id.is_not(None),
                ThingShare.group_id.is_not(None),
                ThingShare.user_id,
                ThingShare.group_id,
            )
        )
    )


def replace_shares(
    session: Session, thing_id: str, shares: Iterable[Share], *, created_by: str | None
) -> list[ThingShare]:
    """Make ``shares`` the Thing's complete list of shares (caller commits)."""
    session.execute(delete(ThingShare).where(ThingShare.thing_id == thing_id))
    session.flush()
    session.add_all(
        ThingShare(
            thing_id=thing_id,
            user_id=share.user_id,
            group_id=share.group_id,
            level=share.level,
            created_by=created_by,
        )
        for share in shares
    )
    session.flush()
    return list_shares(session, thing_id)
