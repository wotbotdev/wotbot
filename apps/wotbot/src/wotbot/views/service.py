"""Resolve a view token to what it shows and the rights it carries."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from typing import Any

from wotbot.agent_api.artifacts import ArtifactStore
from wotbot.agent_api.models import AgentArtifactRecord
from wotbot.auth.actor import actor_for, actor_scope
from wotbot.auth.models import User
from wotbot.auth.providers import get_account_principal, get_agent_principal
from wotbot.catalog.sharing import manages_things
from wotbot.core.config import get_settings
from wotbot.core.database import get_session_factory
from wotbot.core.time import utc_now
from wotbot.panels.models import PanelVersion
from wotbot.tenants.context import tenant_scope
from wotbot.tenants.policy import load_policy
from wotbot.views.embeds import EMBED_PREFIX, read_embed
from wotbot.views.tokens import issue_view_token, read_view_token

# Shown in an <img>, never as a document of its own; SVG could carry script.
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
READ_OPS = frozenset({"readProperty", "observeProperty", "subscribeEvent"})
OPERATE_OPS = frozenset({"writeProperty", "invokeAction"})


@dataclass(frozen=True)
class View:
    kind: str  # panel, plotly or image
    record: AgentArtifactRecord | PanelVersion
    # The caller's principal, limited to what the view needs.
    principal: User
    panel_id: str | None = None
    title: str = ""
    capabilities: tuple[dict[str, Any], ...] = ()
    render_payload: tuple[str, dict[str, str]] | None = None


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


def view_url(
    settings, record: AgentArtifactRecord | None, *, version_id: str | None = None
) -> str | None:
    """The view link for an artifact, or None when it has no view or links are off.

    A panel link keeps showing the version the artifact was made for, or
    ``version_id`` if another version of the same panel is wanted.
    """
    if view_kind(record) is None or _expired(record):
        return None
    if version_id == record.panel_version_id:
        version_id = None
    token = issue_view_token(
        settings, owner=record.owner, artifact_id=record.id, version_id=version_id
    )
    if token is None:
        return None
    return f"{settings.public_ui_origin.rstrip('/')}/v/{token}"


def _expired(record: AgentArtifactRecord) -> bool:
    return record.expires_at is not None and record.expires_at <= utc_now()


def resolve_view(
    token: str, *, settings=None, session_factory=None, consumer: str = "", document: bool = False
) -> View | None:
    """What a token shows, rechecked against the key, the artifact and its panel."""
    settings = settings or get_settings()
    if token.startswith(EMBED_PREFIX):
        grant = read_embed(settings, token)
        if not grant:
            return None
        principal = get_account_principal(grant.account_id, session_factory=session_factory)
        if (
            not principal
            or principal.tenant_id != grant.tenant_id
            or "things:read" not in (principal.scopes or ())
        ):
            return None
        with tenant_scope(grant.tenant_id), actor_scope(actor_for(principal)):
            if not load_policy(grant.tenant_id, session_factory).allows("panels"):
                return None
            return _panel_view(None, principal, session_factory, consumer, document, grant=grant)
    named = read_view_token(settings, token)
    if named is None:
        return None
    owner, artifact_id, version_id = named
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
        if not load_policy(principal.tenant_id, session_factory).allows("panels"):
            return None
        return _panel_view(
            record, principal, session_factory, consumer, document, version_id=version_id
        )


def _panel_view(
    record,
    principal: User,
    session_factory,
    consumer: str,
    document: bool,
    *,
    grant=None,
    version_id: str | None = None,
) -> View | None:
    from wotbot.panels.access import may_see_panel
    from wotbot.panels.data import data_contents
    from wotbot.panels.models import Panel

    panel_id = grant.panel_id if grant else record.artifact_metadata["descriptor"].get("panelId")
    with (session_factory or get_session_factory())() as session:
        panel = session.get(Panel, panel_id) if isinstance(panel_id, str) else None
        if panel is None or not may_see_panel(panel, actor_for(principal)):
            return None
        # Later edits and restores do not change what a link shows.
        version_id = grant.version_id if grant else version_id or record.panel_version_id
        source = session.get(PanelVersion, version_id)
        if source is None or source.panel_id != panel_id:
            return None
        if grant:
            record = source
            principal = replace(
                principal,
                auth_type="view",
                scopes=["things:read"],
                thing_manager=manages_things(principal),
            )
        title, declared = source.title, list(source.capabilities or [])
        # Read markup and attachments from the same authorized revision.
        payload = None
        if document:
            try:
                payload = source.html, data_contents(session, source.data)
            except ValueError:
                return None
    # Filter each operation against the caller before deriving the scope
    # and Thing limits. Every device call must also match one whole entry.
    scopes = set(principal.scopes or ())
    allowed = set()
    if "things:read" in scopes:
        allowed.update(READ_OPS)
    if "things:operate" in scopes:
        allowed.update(OPERATE_OPS)
    capabilities = []
    for entry in declared:
        if not isinstance(entry, dict) or not isinstance(entry.get("thingId"), str):
            continue
        ops = [op for op in entry.get("ops") or [] if op in allowed]
        if ops:
            capabilities.append({**entry, "ops": ops})
    grants = {"things:read"}
    if any(OPERATE_OPS.intersection(entry["ops"]) for entry in capabilities):
        grants.add("things:operate")
    # Scope subscriptions to one frame and its grants. A key that lost rights
    # cannot renew or read handles created under its earlier, broader ones.
    owner = grant.account_id if grant else record.owner
    identity = json.dumps([owner, record.id, consumer, capabilities], sort_keys=True)
    limited = replace(
        principal,
        scopes=sorted(scopes & grants),
        thing_manager=manages_things(principal),
        things=frozenset(entry["thingId"] for entry in capabilities),
        view_subscriber=hashlib.sha256(identity.encode()).hexdigest(),
    )
    return View(
        "panel",
        record,
        limited,
        panel_id=panel_id,
        title=title,
        capabilities=tuple(capabilities),
        render_payload=payload,
    )
