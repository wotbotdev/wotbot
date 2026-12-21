"""Resolve a view token to what it shows and the rights it carries."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from wotbot.agent_api.artifacts import ArtifactStore
from wotbot.agent_api.models import AgentArtifactRecord
from wotbot.auth.actor import actor_for, actor_scope
from wotbot.auth.models import User
from wotbot.auth.providers import get_agent_principal
from wotbot.core.config import get_settings
from wotbot.core.database import get_session_factory
from wotbot.core.time import utc_now
from wotbot.tenants.context import tenant_scope
from wotbot.views.tokens import issue_view_token, read_view_token

# Shown in an <img>, never as a document of its own; SVG could carry script.
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
READ_OPS = frozenset({"readProperty", "observeProperty", "subscribeEvent"})
OPERATE_OPS = frozenset({"writeProperty", "invokeAction"})


@dataclass(frozen=True)
class View:
    kind: str  # panel, plotly or image
    record: AgentArtifactRecord
    # The key's principal, limited to what the view needs.
    principal: User
    panel_id: str | None = None
    title: str = ""
    capabilities: tuple[dict[str, Any], ...] = ()


def view_kind(record: AgentArtifactRecord | None) -> str | None:
    if record is None:
        return None
    metadata = record.artifact_metadata or {}
    if record.panel_version_id and isinstance(metadata.get("descriptor"), dict):
        return "panel"
    if metadata.get("resultKind") == "wotbot.plotly" and isinstance(metadata.get("figure"), dict):
        return "plotly"
    if record.media_type in IMAGE_TYPES and record.executor_artifact_id:
        return "image"
    return None


def view_url(settings, record: AgentArtifactRecord | None) -> str | None:
    """The view link for an artifact, or None when it has no view or links are off."""
    if view_kind(record) is None:
        return None
    token = issue_view_token(settings, owner=record.owner, artifact_id=record.id)
    if token is None:
        return None
    return f"{settings.public_ui_origin.rstrip('/')}/v/{token}"


def _expired(record: AgentArtifactRecord) -> bool:
    return record.expires_at is not None and record.expires_at <= utc_now()


def resolve_view(token: str, *, settings=None, session_factory=None) -> View | None:
    """What a token shows, rechecked against the key, the artifact and its panel."""
    settings = settings or get_settings()
    named = read_view_token(settings, token)
    if named is None:
        return None
    owner, artifact_id = named
    principal = get_agent_principal(owner, session_factory=session_factory, auth_type="view")
    if principal is None or principal.tenant_id is None:
        return None
    with tenant_scope(principal.tenant_id), actor_scope(actor_for(principal)):
        record = ArtifactStore(session_factory)._get(artifact_id, owner)
        kind = view_kind(record)
        if kind is None or _expired(record):
            return None
        if kind != "panel":
            # Charts and images need no device access.
            return View(kind, record, replace(principal, scopes=[], things=frozenset()))
        return _panel_view(record, principal, session_factory)


def _panel_view(record, principal: User, session_factory) -> View | None:
    from wotbot.panels.access import may_see_panel
    from wotbot.panels.models import Panel

    panel_id = record.artifact_metadata["descriptor"].get("panelId")
    with (session_factory or get_session_factory())() as session:
        panel = session.get(Panel, panel_id) if isinstance(panel_id, str) else None
        if panel is None or not may_see_panel(panel, actor_for(principal)):
            return None
        title, declared = panel.title, list(panel.capabilities or [])
    capabilities = []
    for entry in declared:
        if not isinstance(entry, dict) or not isinstance(entry.get("thingId"), str):
            continue
        ops = [op for op in entry.get("ops") or [] if op in READ_OPS | OPERATE_OPS]
        if ops:
            capabilities.append({**entry, "ops": ops})
    operates = any(set(entry["ops"]) & OPERATE_OPS for entry in capabilities)
    granted = {"things:read", "things:operate"} if operates else {"things:read"}
    limited = replace(
        principal,
        scopes=[scope for scope in principal.scopes or [] if scope in granted],
        things=frozenset(entry["thingId"] for entry in capabilities),
    )
    # The browser's bridge refuses what the key cannot do, with a clear reason.
    if "things:operate" not in limited.scopes:
        capabilities = [
            {**entry, "ops": [op for op in entry["ops"] if op not in OPERATE_OPS]}
            for entry in capabilities
        ]
        capabilities = [entry for entry in capabilities if entry["ops"]]
    return View(
        "panel",
        record,
        limited,
        panel_id=panel_id,
        title=title,
        capabilities=tuple(capabilities),
    )
