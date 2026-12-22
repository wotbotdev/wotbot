"""Who may see a panel.

Panels are private to their creator. A personal API key counts as its owner.
People who manage Things and the internal UI credential used for rendering
can see all panels, including those without an owner.
"""

from __future__ import annotations

from sqlalchemy import ColumnElement, false, or_

from wotbot.auth.actor import Actor
from wotbot.panels.models import Panel

_SEES_EVERY_PANEL = ("things:write",)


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


def may_see_panel(panel: Panel, actor: Actor | None) -> bool:
    if sees_every_panel(actor):
        return True
    if actor is None:
        return False
    return (panel.owner_user_id is not None and panel.owner_user_id == actor.user_id) or (
        panel.owner_api_key_id is not None and panel.owner_api_key_id == actor.api_key_id
    )


def owner_of_new_panel(actor: Actor | None) -> tuple[str | None, str | None]:
    if actor is None:
        return None, None
    return actor.user_id, actor.api_key_id
