"""Share panels: with whom, at which level, and whether that opens up their Things."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from wotbot.auth.actor import current_actor
from wotbot.catalog.models import Thing
from wotbot.catalog.sharing import people_to_share_with
from wotbot.core.scopes import GROUP_ADMIN_SCOPE
from wotbot.panels.access import covers, sees_every_panel
from wotbot.panels.models import Panel, PanelShare
from wotbot.tenants.context import all_tenants_scope, current_tenant_id
from wotbot.users.groups import GroupMember, UserGroup, administered_groups
from wotbot.users.models import UserAccount


@dataclass(frozen=True)
class WantedShare:
    user_id: str | None
    group_id: str | None
    level: str
    include_things: bool


def _administered(session: Session) -> set[str]:
    actor = current_actor()
    if actor is None or not actor.can(GROUP_ADMIN_SCOPE):
        return set()
    return set(administered_groups(session, actor.user_id))


def candidates(session: Session) -> dict[str, Any]:
    """With whom the caller may share panels, and with whom their Things as well.

    Admins with anyone. Everyone else with the groups they are in and the people
    there; including Things only as far as they may share Things themselves.
    """
    actor = current_actor()
    if sees_every_panel(actor):
        found = people_to_share_with(session)
        for grantee in [*found["groups"], *found["people"]]:
            grantee["things"] = True
        return found
    if actor is None or actor.user_id is None:
        return {"everyone": False, "groups": [], "people": []}
    administered = _administered(session)
    tenant = current_tenant_id()
    # Postgres shows members only their own memberships. They may know the
    # people of their own groups here.
    with all_tenants_scope():
        own = set(
            session.scalars(
                select(GroupMember.group_id).where(
                    GroupMember.tenant_id == tenant, GroupMember.user_id == actor.user_id
                )
            )
        )
        in_own = (GroupMember.tenant_id == tenant, GroupMember.group_id.in_(own))
        groups = session.execute(
            select(UserGroup.id, UserGroup.name, func.count(GroupMember.user_id))
            .join(GroupMember, GroupMember.group_id == UserGroup.id)
            .where(UserGroup.tenant_id == tenant, *in_own)
            .group_by(UserGroup.id, UserGroup.name)
            .order_by(func.lower(UserGroup.name))
        ).all()
        members = session.execute(
            select(
                UserAccount.id, UserAccount.display_name, UserAccount.email, GroupMember.group_id
            )
            .join(GroupMember, GroupMember.user_id == UserAccount.id)
            .where(
                UserAccount.tenant_id == tenant,
                UserAccount.is_active,
                UserAccount.id != actor.user_id,
                *in_own,
            )
            .order_by(func.lower(func.coalesce(UserAccount.display_name, UserAccount.email)))
        ).all()
    people: dict[str, dict[str, Any]] = {}
    for user_id, name, email, group_id in members:
        person = people.setdefault(user_id, {"id": user_id, "name": name or email, "things": False})
        person["things"] = person["things"] or group_id in administered
    return {
        "everyone": False,
        "groups": [
            {"id": group_id, "name": name, "members": count, "things": group_id in administered}
            for group_id, name, count in groups
        ],
        "people": list(people.values()),
    }


def things_of(session: Session, panel: Panel) -> list[dict[str, Any]]:
    """What the panel does with which Thing, and whether the caller may share that."""
    entries = panel.capabilities or []
    ids = {entry["thingId"] for entry in entries}
    known = {
        row.id: row
        for row in session.execute(
            select(Thing.id, Thing.title, Thing.group_id).where(Thing.id.in_(ids))
        )
    }
    every = sees_every_panel(current_actor())
    administered = set() if every else _administered(session)
    things = []
    for thing_id in dict.fromkeys(entry["thingId"] for entry in entries):
        thing = known.get(thing_id)
        things.append(
            {
                "id": thing_id,
                "title": thing.title if thing else None,
                "capabilities": [
                    {"ops": entry["ops"], "affordances": entry.get("affordances") or []}
                    for entry in entries
                    if entry["thingId"] == thing_id
                ],
                "may_share": thing is not None and (every or thing.group_id in administered),
            }
        )
    return things


def list_panel_shares(session: Session, panel_id: str) -> list[PanelShare]:
    return list(
        session.scalars(
            select(PanelShare).where(PanelShare.panel_id == panel_id).order_by(PanelShare.id)
        )
    )


def describe_sharing(session: Session, panel: Panel, version_id: str | None) -> dict[str, Any]:
    may_share_with = candidates(session)
    names = {
        grantee["id"]: grantee["name"]
        for grantee in [*may_share_with["groups"], *may_share_with["people"]]
    }
    things = things_of(session, panel)
    return {
        "panel_id": panel.id,
        "version_id": version_id,
        "things": things,
        "may_include_things": all(thing["may_share"] for thing in things),
        "has_data": bool(panel.data),
        "shares": [
            {
                "user_id": share.user_id,
                "group_id": share.group_id,
                "name": names.get(share.user_id or share.group_id or ""),
                "level": share.level,
                "includes_things": share.capabilities is not None,
                # The panel does more now than this share was made for.
                "outdated": share.capabilities is not None
                and not covers(share.capabilities, panel.capabilities or []),
            }
            for share in list_panel_shares(session, panel.id)
        ],
        "may_share_with": may_share_with,
    }


def replace_panel_shares(
    session: Session,
    panel: Panel,
    shares: Iterable[WantedShare],
    *,
    approve_changes: bool,
    created_by: str | None,
) -> None:
    """Make ``shares`` the panel's complete list (the caller holds its lock and commits).

    Shares that stay as they are keep their row: the caller may not be allowed to
    make them again. ``approve_changes`` renews what they include.
    """
    wanted: dict[tuple[str | None, str | None], WantedShare] = {}
    for share in shares:
        if share.user_id is not None and share.group_id is not None:
            raise HTTPException(422, "A share is for a user or a group, not both")
        if (share.user_id, share.group_id) in wanted:
            raise HTTPException(422, "Each user, each group and everyone may appear once")
        wanted[share.user_id, share.group_id] = share
    kept = set()
    for current in list_panel_shares(session, panel.id):
        grantee = (current.user_id, current.group_id)
        share = wanted.get(grantee)
        if (
            share is not None
            and share.level == current.level
            and share.include_things == (current.capabilities is not None)
            and not (
                approve_changes
                and share.include_things
                and not covers(current.capabilities or [], panel.capabilities or [])
            )
        ):
            kept.add(grantee)
        else:
            session.delete(current)
    added = [share for grantee, share in wanted.items() if grantee not in kept]
    _refuse_strangers(session, added)
    if any(share.include_things for share in added) and not all(
        thing["may_share"] for thing in things_of(session, panel)
    ):
        raise HTTPException(
            403,
            "Only someone who manages all Things of this panel can share it including "
            "access to them. Share it without, or ask an admin.",
        )
    session.flush()
    session.add_all(
        PanelShare(
            panel_id=panel.id,
            user_id=share.user_id,
            group_id=share.group_id,
            level=share.level,
            capabilities=(panel.capabilities or []) if share.include_things else None,
            created_by=created_by,
        )
        for share in added
    )
    session.flush()


def _refuse_strangers(session: Session, shares: list[WantedShare]) -> None:
    if not shares:
        return
    allowed = candidates(session)
    groups = {group["id"]: group["things"] for group in allowed["groups"]}
    people = {person["id"]: person["things"] for person in allowed["people"]}
    for share in shares:
        if share.group_id is not None:
            things = groups.get(share.group_id)
        elif share.user_id is not None:
            things = people.get(share.user_id)
        else:
            things = True if allowed["everyone"] else None
        if things is None:
            raise HTTPException(
                403,
                "You can share panels only with your own groups and the people in them; "
                "admins with everyone. You can stop other shares, but not add or change them.",
            )
        if share.include_things and not things:
            raise HTTPException(
                403,
                "You can include access to the Things only for groups you are an admin of "
                "and the people in them.",
            )
