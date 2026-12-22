"""Who may open a panel, and what it may do for them.

A panel belongs to its creator; a personal API key counts as its owner. People
who manage Things and the internal UI credential also see every panel. Everyone
else opens a panel only once it is shared with them, with a group of theirs or
with the whole tenant (``PanelShare``), at one of two levels:

* ``view``: open the panel and read live data;
* ``use``: also write properties and invoke actions through it.

What a panel does with devices is decided for each call (``panels/opening.py``).
It never exceeds what the panel declares nor what its creator may do now. Beyond
that, the person needs access to the Thing as well, unless the share includes it.
Such a share names the Things and operations that its maker, who had to manage
these Things, approved. Changing the panel later does not extend it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import ColumnElement, and_, false, or_, select
from sqlalchemy.orm import Session

from wotbot.auth.actor import Actor
from wotbot.panels.models import Panel, PanelShare
from wotbot.users.groups import GroupMember

READ_OPS = frozenset({"readProperty", "observeProperty", "subscribeEvent"})
OPERATE_OPS = frozenset({"writeProperty", "invokeAction"})

_SEES_EVERY_PANEL = ("things:write",)
_FOR_EVERYONE = and_(PanelShare.user_id.is_(None), PanelShare.group_id.is_(None))


def ops_at(level: str | None) -> frozenset[str]:
    """What ``view``, ``use`` or ``manage`` of a panel or a Thing allows."""
    if level is None:
        return frozenset()
    return READ_OPS if level == "view" else READ_OPS | OPERATE_OPS


def sees_every_panel(actor: Actor | None) -> bool:
    return actor is not None and any(actor.can(scope) for scope in _SEES_EVERY_PANEL)


def owned_by(actor: Actor | None) -> ColumnElement[bool]:
    """SQL condition for the panels ``actor`` made."""
    conditions = []
    if actor is not None and actor.user_id is not None:
        conditions.append(Panel.owner_user_id == actor.user_id)
    if actor is not None and actor.api_key_id is not None:
        conditions.append(Panel.owner_api_key_id == actor.api_key_id)
    return or_(*conditions) if conditions else false()


def shared_with(actor: Actor | None) -> ColumnElement[bool]:
    """SQL condition for the shares that concern ``actor``."""
    if actor is None:
        return false()
    if actor.user_id is None:
        return _FOR_EVERYONE
    groups = select(GroupMember.group_id).where(GroupMember.user_id == actor.user_id)
    return or_(_FOR_EVERYONE, PanelShare.user_id == actor.user_id, PanelShare.group_id.in_(groups))


def visible_to(actor: Actor | None) -> ColumnElement[bool]:
    """SQL condition for the panels ``actor`` may open: their own and shared ones."""
    shared = select(PanelShare.panel_id).where(shared_with(actor))
    return or_(owned_by(actor), Panel.id.in_(shared))


def is_own(panel: Panel, actor: Actor | None) -> bool:
    if actor is None:
        return False
    return (panel.owner_user_id is not None and panel.owner_user_id == actor.user_id) or (
        panel.owner_api_key_id is not None and panel.owner_api_key_id == actor.api_key_id
    )


def shares_for(
    session: Session, actor: Actor | None, panel_ids: Iterable[str]
) -> dict[str, list[PanelShare]]:
    found: dict[str, list[PanelShare]] = {}
    ids = list(panel_ids)
    if ids:
        statement = select(PanelShare).where(PanelShare.panel_id.in_(ids), shared_with(actor))
        for share in session.scalars(statement):
            found.setdefault(share.panel_id, []).append(share)
    return found


def level_of(shares: Iterable[PanelShare]) -> str | None:
    levels = {share.level for share in shares}
    return "use" if "use" in levels else "view" if levels else None


def panel_levels(
    session: Session, panels: Iterable[Panel], actor: Actor | None
) -> dict[str, str | None]:
    """``manage`` (change and share), ``use`` or ``view`` per panel; None: not theirs to open."""
    every = sees_every_panel(actor)
    levels: dict[str, str | None] = {}
    others = []
    for panel in panels:
        if every or is_own(panel, actor):
            levels[panel.id] = "manage"
        else:
            others.append(panel.id)
    shares = shares_for(session, actor, others)
    return levels | {panel_id: level_of(shares.get(panel_id, ())) for panel_id in others}


def panel_level(session: Session, panel: Panel, actor: Actor | None) -> str | None:
    return panel_levels(session, [panel], actor)[panel.id]


def owner_of_new_panel(actor: Actor | None) -> tuple[str | None, str | None]:
    if actor is None:
        return None, None
    return actor.user_id, actor.api_key_id


def limit_ops(
    capabilities: Iterable[Mapping[str, Any]], ops: frozenset[str]
) -> list[dict[str, Any]]:
    limited = []
    for entry in capabilities:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("thingId"), str):
            continue
        kept = [op for op in entry.get("ops") or [] if op in ops]
        if kept:
            limited.append({**entry, "ops": kept})
    return limited


def _common(
    declared: Mapping[str, Any], approved: Mapping[str, Any], ops: frozenset[str]
) -> dict[str, Any] | None:
    """What two entries for the same Thing both allow; no affordances means any."""
    both = [op for op in declared["ops"] if op in approved["ops"] and op in ops]
    names, others = declared.get("affordances") or [], approved.get("affordances") or []
    if names and others:
        names = [name for name in names if name in others]
        if not names:
            return None
    return {**declared, "ops": both, "affordances": names or others} if both else None


def allowed_capabilities(
    declared: Iterable[Mapping[str, Any]],
    *,
    level: str,
    approved: Iterable[Mapping[str, Any]],
    creator: Mapping[str, str],
    viewer: Mapping[str, str],
) -> list[dict[str, Any]]:
    """What a panel may do for one person now.

    ``creator`` and ``viewer`` hold each one's level per visible Thing, ``approved``
    what shares with this person include, limited to the level of each share.
    """
    approved = list(approved)
    allowed: list[dict[str, Any]] = []
    for entry in limit_ops(declared, ops_at(level)):
        thing_id = entry["thingId"]
        possible = ops_at(creator.get(thing_id))
        own = possible & ops_at(viewer.get(thing_id))
        allowed += limit_ops([entry], own)
        for grant in approved:
            if grant["thingId"] == thing_id and (more := _common(entry, grant, possible - own)):
                allowed.append(more)
    return allowed


def covers(approved: Iterable[Mapping[str, Any]], declared: Iterable[Mapping[str, Any]]) -> bool:
    """Whether everything the panel declares was approved."""
    approved = list(approved)

    def approves(thing_id: str, op: str, name: str | None) -> bool:
        return any(
            grant["thingId"] == thing_id
            and op in grant["ops"]
            and (not grant.get("affordances") or name in grant["affordances"])
            for grant in approved
        )

    return all(
        approves(entry["thingId"], op, name)
        for entry in declared
        for op in entry["ops"]
        for name in (entry.get("affordances") or [None])
    )
