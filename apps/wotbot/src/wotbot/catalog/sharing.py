"""Who may see and use each Thing of a tenant.

Whoever manages Things (``THING_MANAGER_SCOPES``: may change or delete them or
their credentials) sees and operates every Thing of the tenant. A Thing may also
belong to a group (``Thing.group_id``), whose admins (``GROUP_ADMIN_SCOPE``) manage
it too. Everyone else sees a Thing only once an
admin shares it with them, with a group they are in or with the whole tenant, at
one of two levels:

* ``view``: see the Thing and read its live data;
* ``use``: also write its properties and invoke its actions through WoTBot,
  which applies the credentials stored for it without showing them.

A group being shared with says nothing about who manages the Thing. Its members
get what the share grants, its admins as well, unless the Thing belongs to it.

Postgres enforces who sees what (migration ``0001_initial``): the
policies on ``things``, the search index and credentials admit only Things
shared with the person in ``wotbot.user_id``, with a group of theirs or with the
tenant, unless ``wotbot.thing_access`` is ``all``. With ``groups``, they admit those
of the groups the person administers as well, also for changing them.
:func:`thing_access` decides those settings
for each transaction. Using a Thing cannot be enforced by a table policy, so
:func:`require_usable_thing` checks it before WoTBot forwards a write or an
action to the WoT runtime.

The policies are the second line. :func:`require_thing_right` checks first, says
why something is refused, and tells apart what they do not: whether a key may
change Things or only read their credentials.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Identity,
    Index,
    Text,
    and_,
    func,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from wotbot.core.orm import Base
from wotbot.core.scopes import GROUP_ADMIN_SCOPE, THING_MANAGER_SCOPES
from wotbot.tenants.orm import TenantScoped
from wotbot.users.groups import GroupMember, UserGroup, administered_groups, unknown_ids
from wotbot.users.models import UserAccount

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
    return getattr(actor, "thing_manager", False) or any(
        scope in scopes for scope in THING_MANAGER_SCOPES
    )


class ThingNotUsableError(PermissionError):
    """The Thing is shared with the caller for viewing only."""


class PropertyNotWritableError(PermissionError):
    """The property is read-only in the Thing Description."""


def thing_access() -> tuple[str, str]:
    """The database settings for the current context: (``all`` | ``groups`` | ``shared``, user id).

    Across all tenants, for internal services and for whoever manages Things,
    every Thing; otherwise the Things shared with the actor's user, a group of
    theirs or the tenant, and for group admins those of their groups.
    With nobody to act for, only Things shared with the whole tenant.
    """
    from wotbot.auth.actor import current_actor
    from wotbot.tenants.context import all_tenants_active

    if all_tenants_active():
        return "all", ""
    actor = current_actor()
    if actor is None:
        return "shared", ""
    if actor.service or manages_things(actor):
        return "all", actor.user_id or ""
    if actor.user_id and actor.can(GROUP_ADMIN_SCOPE):
        return "groups", actor.user_id
    return "shared", actor.user_id or ""


def _own_groups(session: Session) -> dict[str, str]:
    """The groups whose Things the caller manages as their admin: names by ID."""
    from wotbot.auth.actor import current_actor

    actor = current_actor()
    if actor is None or not actor.can(GROUP_ADMIN_SCOPE):
        return {}
    return administered_groups(session, actor.user_id)


def _in_whole_tenant(scope: str) -> bool:
    from wotbot.auth.actor import current_actor

    actor = current_actor()
    return actor is not None and actor.can(scope)


def require_thing_right(session: Session, thing_id: str, scope: str) -> None:
    """Refuse unless the caller may do with this Thing what ``scope`` grants.

    Either they hold the scope, for every Thing of the tenant, or they are an
    admin of the group that the Thing belongs to.
    """
    from wotbot.catalog.models import Thing

    if _in_whole_tenant(scope):
        return
    thing = session.execute(select(Thing.group_id).where(Thing.id == thing_id)).one_or_none()
    if thing is None:
        raise HTTPException(status_code=404, detail="Thing not found")
    if thing.group_id is None or thing.group_id not in _own_groups(session):
        raise HTTPException(
            status_code=403,
            detail=f"Thing '{thing_id}' does not belong to a group you are an admin of. "
            "You can see it because it is shared with you. Nothing was changed.",
        )


def group_for_new_thing(session: Session, group_id: str | None) -> str | None:
    """The group a new Thing belongs to, as far as the caller may choose it."""
    if _in_whole_tenant("things:write"):
        if group_id is not None:
            _require_group(session, group_id)
        return group_id
    own = _own_groups(session)
    if group_id is None and len(own) > 1:
        raise HTTPException(
            status_code=422,
            detail="Say which of your groups the Thing belongs to (group_id): "
            + ", ".join(f"{name} ({own_id})" for own_id, name in own.items()),
        )
    if group_id is None and own:
        return next(iter(own))
    if group_id is None or group_id not in own:
        raise HTTPException(
            status_code=403, detail="You can add Things only to groups you are an admin of"
        )
    return group_id


def move_thing(session: Session, thing_id: str, group_id: str | None) -> None:
    """Have a Thing belong to another group, or to none (caller commits)."""
    from wotbot.catalog.models import Thing

    current = session.scalar(select(Thing.group_id).where(Thing.id == thing_id))
    if group_id == current:
        return
    if not _in_whole_tenant("things:write") and group_id not in _own_groups(session):
        raise HTTPException(
            status_code=403, detail="You can move Things only to groups you are an admin of"
        )
    if group_id is not None:
        _require_group(session, group_id)
        refuse_virtual_thing(session, thing_id)
    session.execute(update(Thing).where(Thing.id == thing_id).values(group_id=group_id))


def _require_group(session: Session, group_id: str) -> None:
    if unknown_ids(session, UserGroup, {group_id}):
        raise HTTPException(status_code=422, detail=f"Unknown group in this tenant: {group_id}")


def refuse_virtual_thing(session: Session, thing_id: str) -> None:
    """Keep virtual Things to the tenant's admins, who define what they do."""
    from wotbot.virtual_things.db import VirtualThing

    if session.scalar(select(VirtualThing.id).where(VirtualThing.id == thing_id)) is not None:
        raise HTTPException(
            status_code=409,
            detail=f"'{thing_id}' is a virtual Thing. It cannot belong to a group.",
        )


def describe_access(session: Session, thing_ids: Iterable[str]) -> dict[str, dict]:
    """What the caller may do with each (visible) Thing, for showing it.

    ``access`` is ``manage``, ``use`` or ``view``. Managers also get ``group``, which
    the Thing belongs to (or None), and ``sharing``:
    the level shared with everyone in the tenant (or None) and how many groups
    and people have a share of their own.
    """
    ids = list(thing_ids)
    if not ids:
        return {}
    mode, user_id = thing_access()
    groups = _groups_of(session, ids)
    managed = set(ids)
    if mode != "all":
        own = _own_groups(session)
        managed = {thing_id for thing_id, group in groups.items() if group["id"] in own}
    query = select(
        ThingShare.thing_id, ThingShare.user_id, ThingShare.group_id, ThingShare.level
    ).where(ThingShare.thing_id.in_(ids))
    if mode != "all":
        query = query.where(or_(_for_person(user_id), ThingShare.thing_id.in_(managed)))
    rows = session.execute(query).all()
    described: dict[str, dict] = {}
    for thing_id in ids:
        shares = [row for row in rows if row.thing_id == thing_id]
        if thing_id in managed:
            described[thing_id] = {
                "access": "manage",
                "group": groups.get(thing_id),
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


def _groups_of(session: Session, thing_ids: list[str]) -> dict[str, dict[str, str]]:
    """The group each Thing belongs to, where the caller may know it."""
    from wotbot.catalog.models import Thing

    rows = session.execute(
        select(Thing.id, UserGroup.id, UserGroup.name)
        .join(UserGroup, UserGroup.id == Thing.group_id)
        .where(Thing.id.in_(thing_ids))
    )
    return {thing_id: {"id": group_id, "name": name} for thing_id, group_id, name in rows}


def caller_level(session: Session, thing_id: str) -> str | None:
    """``manage``, ``use`` or ``view`` for the current caller, or None if not visible."""
    from wotbot.catalog.models import Thing

    thing = session.execute(select(Thing.group_id).where(Thing.id == thing_id)).one_or_none()
    if thing is None:
        return None
    mode, user_id = thing_access()
    if mode == "all" or (thing.group_id is not None and thing.group_id in _own_groups(session)):
        return "manage"
    levels = set(
        session.scalars(
            select(ThingShare.level).where(ThingShare.thing_id == thing_id, _for_person(user_id))
        )
    )
    return "use" if "use" in levels else "view"


def require_usable_thing(thing_id: str) -> None:
    """Refuse to operate a Thing the caller may only view (or not see at all)."""
    from wotbot.auth.actor import current_actor
    from wotbot.core.database import get_session_factory
    from wotbot.tenants.visibility import ThingNotVisibleError

    actor = current_actor()
    with get_session_factory()() as session:
        level = caller_level(session, thing_id)
    if level is None or (actor is not None and not actor.reaches(thing_id)):
        raise ThingNotVisibleError(f"Thing '{thing_id}' was not found")
    if level == "view":
        raise ThingNotUsableError(
            f"Thing '{thing_id}' is shared with the person you act for to view, not to "
            "use: they may read it but not write its properties or invoke its actions. "
            "Nothing was done. An administrator can share it with them for use."
        )


def require_writable_property(thing_id: str, property_name: str) -> None:
    """Refuse to write a property the Thing Description marks read-only.

    The runtime would fail too, but as a gateway error with node-wot's wording
    ("did not get suitable form"), which tells neither the agent nor a panel
    what is wrong. Unknown properties are left to the runtime.
    """
    from wotbot.catalog.models import Thing
    from wotbot.core.database import get_session_factory

    with get_session_factory()() as session:
        document = session.scalar(select(Thing.document).where(Thing.id == thing_id))
    if not isinstance(document, dict):
        return
    schema = (document.get("properties") or {}).get(property_name)
    if not isinstance(schema, dict) or schema.get("readOnly") is not True:
        return
    actions = sorted((document.get("actions") or {}).keys())
    raise PropertyNotWritableError(
        f"Property '{property_name}' of Thing '{thing_id}' is read-only: it can be read "
        "but not written. Nothing was done."
        + (f" The Thing's actions are: {', '.join(actions)}." if actions else "")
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


def people_to_share_with(session: Session) -> dict[str, Any]:
    """With whom the caller may share Things they manage.

    The tenant's admins with anyone in it; group admins with their groups and
    the people in them.
    """
    everyone = _in_whole_tenant("things:write")
    groups = select(UserGroup.id, UserGroup.name, func.count(GroupMember.user_id))
    groups = groups.outerjoin(GroupMember, GroupMember.group_id == UserGroup.id)
    people = select(UserAccount).where(UserAccount.is_active, UserAccount.role == "member")
    if not everyone:
        own = list(_own_groups(session))
        groups = groups.where(UserGroup.id.in_(own))
        members = select(GroupMember.user_id).where(GroupMember.group_id.in_(own))
        people = people.where(UserAccount.id.in_(members))
    rows = session.execute(
        groups.group_by(UserGroup.id, UserGroup.name).order_by(func.lower(UserGroup.name))
    )
    return {
        "everyone": everyone,
        "groups": [
            {"id": group_id, "name": name, "members": count} for group_id, name, count in rows
        ],
        "people": [
            {"id": account.id, "name": account.display_name or account.email}
            | ({"email": account.email} if account.display_name else {})
            for account in session.scalars(people.order_by(func.lower(UserAccount.email)))
        ],
    }


def _refuse_strangers(session: Session, shares: Iterable[Share]) -> None:
    """Keep group admins from sharing beyond their groups and the people in them."""
    if _in_whole_tenant("things:write"):
        return
    own = set(_own_groups(session))
    members = set(session.scalars(select(GroupMember.user_id).where(GroupMember.group_id.in_(own))))
    if not all(share.group_id in own or share.user_id in members for share in shares):
        raise HTTPException(
            status_code=403,
            detail="As a group admin you can share Things only with your groups and the people "
            "in them. You can stop other shares, but not add or change them.",
        )


def replace_shares(
    session: Session, thing_id: str, shares: Iterable[Share], *, created_by: str | None
) -> list[ThingShare]:
    """Make ``shares`` the Thing's complete list of shares (caller commits).

    Shares that stay as they are keep their row: group admins may not be allowed
    to make them again. Raises ``KeyError`` for a Thing the caller cannot see.
    """
    from wotbot.catalog.models import Thing

    # Even an empty share list needs a stable row to serialize replacements.
    parent = session.scalar(select(Thing.id).where(Thing.id == thing_id).with_for_update())
    if parent is None:
        raise KeyError(thing_id)
    wanted = {(share.user_id, share.group_id): share for share in shares}
    unchanged = set()
    for current in list_shares(session, thing_id):
        share = wanted.get((current.user_id, current.group_id))
        if share is not None and share.level == current.level:
            unchanged.add((current.user_id, current.group_id))
        else:
            session.delete(current)
    added = [share for grantee, share in wanted.items() if grantee not in unchanged]
    _refuse_strangers(session, added)
    session.flush()
    session.add_all(
        ThingShare(
            thing_id=thing_id,
            user_id=share.user_id,
            group_id=share.group_id,
            level=share.level,
            created_by=created_by,
        )
        for share in added
    )
    session.flush()
    return list_shares(session, thing_id)
