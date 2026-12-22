"""Open a panel for one person: what it may do with devices, and as whom.

Device calls made through a panel run with its creator's identity, so that they
reach the Things a share includes. That identity is limited to the capabilities
``panels/access.py`` allows this person, and worked out again for each call, so
revoking a share or a right takes effect at once.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy import select

from wotbot.auth.actor import actor_for, actor_scope
from wotbot.auth.models import User
from wotbot.auth.providers import get_account_principal, get_agent_principal
from wotbot.catalog.models import Thing
from wotbot.catalog.sharing import describe_access, manages_things
from wotbot.core.database import get_session_factory
from wotbot.core.scopes import GROUP_ADMIN_SCOPE
from wotbot.panels.access import (
    OPERATE_OPS,
    allowed_capabilities,
    is_own,
    level_of,
    limit_ops,
    ops_at,
    sees_every_panel,
    shares_for,
)
from wotbot.panels.models import Panel, PanelVersion
from wotbot.tenants.context import tenant_scope
from wotbot.tenants.policy import load_policy

# Whose browser may act through a panel by naming it.
_PEOPLE = frozenset({"session", "development"})


@dataclass(frozen=True)
class OpenPanel:
    panel_id: str
    capabilities: tuple[dict[str, Any], ...]
    # The creator's identity, limited to these capabilities.
    principal: User
    viewer: User


def thing_levels(principal: User | None, thing_ids: Iterable[str], session_factory) -> dict:
    """What someone may do with each of these Things: ``manage``, ``use`` or ``view``."""
    scopes = principal.scopes or () if principal is not None else ()
    ids = set(thing_ids)
    if principal is None or "things:read" not in scopes or not ids:
        return {}
    with actor_scope(actor_for(principal)), session_factory() as session:
        visible = session.scalars(select(Thing.id).where(Thing.id.in_(ids))).all()
        levels = {
            thing_id: access["access"]
            for thing_id, access in describe_access(session, visible).items()
        }
    if "things:operate" not in scopes:
        return dict.fromkeys(levels, "view")
    return levels


def _creator(panel: Panel, viewer: User, session_factory) -> User | None:
    if panel.owner_user_id is not None:
        found = get_account_principal(panel.owner_user_id, session_factory=session_factory)
    elif panel.owner_api_key_id is not None:
        found = get_agent_principal(panel.owner_api_key_id, session_factory=session_factory)
    else:
        # Made without sign-in, by the operator, who may do everything.
        return viewer
    return found if found is not None and found.tenant_id == panel.tenant_id else None


def open_panel(
    viewer: User,
    panel_id: str,
    *,
    session_factory=None,
    consumer: str = "",
    version_id: str | None = None,
    read_only: bool = False,
) -> OpenPanel | None:
    """The panel as ``viewer`` may use it now, or None if they may not open it.

    ``consumer`` names one page; its subscriptions are its own. ``version_id`` is
    the version on show, if that is not the current one.
    """
    if viewer.tenant_id is None:
        return None
    sessions = session_factory or get_session_factory()
    with tenant_scope(viewer.tenant_id), actor_scope(actor_for(viewer)) as actor:
        if not load_policy(viewer.tenant_id, session_factory).allows("panels"):
            return None
        with sessions() as session:
            panel = session.get(Panel, panel_id)
            if panel is None:
                return None
            shares = shares_for(session, actor, [panel_id]).get(panel_id, [])
            every = is_own(panel, actor) or sees_every_panel(actor)
            level = "use" if every else level_of(shares)
            if level is None:
                return None
            declared = panel.capabilities or []
            if version_id is not None:
                version = session.get(PanelVersion, version_id)
                if version is None or version.panel_id != panel_id:
                    return None
                declared = version.capabilities or []
            approved = [
                entry
                for share in shares
                for entry in limit_ops(share.capabilities or [], ops_at(share.level))
            ]
            session.expunge(panel)
        creator = _creator(panel, viewer, session_factory)
        things = {entry["thingId"] for entry in limit_ops(declared, ops_at("use"))}
        capabilities = allowed_capabilities(
            declared,
            level="view" if read_only else level,
            approved=approved,
            creator=thing_levels(creator, things, sessions),
            viewer=thing_levels(viewer, things, sessions),
        )
    # Without a creator there are no capabilities either, only an identity.
    acting = creator or replace(viewer, scopes=[], thing_manager=False)
    scopes = {"things:read"}
    if any(OPERATE_OPS.intersection(entry["ops"]) for entry in capabilities):
        scopes.add("things:operate")
    if GROUP_ADMIN_SCOPE in (acting.scopes or ()):
        # They see the Things of their group by it.
        scopes.add(GROUP_ADMIN_SCOPE)
    who = viewer.account_id or viewer.api_key_id or viewer.user_id
    identity = json.dumps([who, panel_id, consumer, capabilities], sort_keys=True)
    principal = replace(
        acting,
        # The development UI names its tenant in a header, which only it may do.
        auth_type="development" if viewer.auth_type == "development" else "view",
        scopes=sorted(scopes),
        thing_manager=manages_things(acting),
        things=frozenset(entry["thingId"] for entry in capabilities),
        view_subscriber=hashlib.sha256(identity.encode()).hexdigest(),
    )
    return OpenPanel(panel_id, tuple(capabilities), principal, viewer)


def through_panel(request: Request, viewer: User) -> User:
    """The principal of a device call a person makes through the panel it names."""
    panel_id = request.query_params.get("panel")
    if panel_id is None:
        return viewer
    if viewer.auth_type not in _PEOPLE:
        raise HTTPException(403, "Only signed-in people act through panels")
    opened = open_panel(
        viewer,
        panel_id,
        session_factory=getattr(request.app.state, "orm_session_factory", None),
        consumer=request.query_params.get("view_session", ""),
    )
    if opened is None:
        raise HTTPException(404, "Panel not found")
    request.state.view = opened
    return opened.principal
