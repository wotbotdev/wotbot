"""Who may see a panel.

Panels are private to whoever made them, in a chat or through the agent API
(a key a user created counts as that user), as jobs are. People who manage
Things (tenant admins) and platform managers (such as the UI server's own
credential, which panel hosts render with) see every panel, including those
without an owner: made without sign-in, or before panels had owners.
"""

from __future__ import annotations

from sqlalchemy import ColumnElement, false, or_

from wotbot.auth.actor import Actor
from wotbot.panels.models import Panel

_SEES_EVERY_PANEL = ("things:write", "platform:manage")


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
