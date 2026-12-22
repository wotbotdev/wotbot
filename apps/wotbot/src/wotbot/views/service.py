"""Resolve a view token to what it shows and the rights it carries.

View links show one chart or picture of an agent result to whoever has the link,
for ``LINK_LIFETIME``. They never reach devices, and panels have none: people open
those with their own sign-in (``panels/opening.py``). Embed tokens show a panel,
read-only, in the frame of a host application that vouches for the person.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

from wotbot.agent_api.artifacts import ArtifactStore
from wotbot.agent_api.models import AgentArtifactRecord
from wotbot.auth.models import User
from wotbot.auth.providers import get_account_principal, get_agent_principal
from wotbot.core.config import get_settings
from wotbot.core.database import get_session_factory
from wotbot.core.time import utc_now
from wotbot.panels.data import data_contents
from wotbot.panels.models import PanelVersion
from wotbot.panels.opening import open_panel
from wotbot.tenants.context import tenant_scope
from wotbot.views.embeds import EMBED_PREFIX, Embed, read_embed
from wotbot.views.tokens import issue_view_token, read_view_token

# Shown in an <img>, never as a document of its own; SVG could carry script.
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
# Counted from when the result was made, so asking again does not extend it.
LINK_LIFETIME = timedelta(days=7)


@dataclass(frozen=True)
class View:
    kind: str  # panel, plotly or image
    record: AgentArtifactRecord | PanelVersion
    # Whom requests with the token act as, limited to what the view needs.
    principal: User
    panel_id: str | None = None
    title: str = ""
    capabilities: tuple[dict[str, Any], ...] = ()
    render_payload: tuple[str, dict[str, str]] | None = None


def view_kind(record: AgentArtifactRecord | None) -> str | None:
    if record is None or record.panel_version_id:
        return None
    metadata = record.artifact_metadata or {}
    if metadata.get("resultKind") == "wotbot.plotly" and isinstance(metadata.get("figure"), dict):
        return "plotly"
    if record.media_type in IMAGE_TYPES and record.executor_artifact_id:
        return "image"
    return None


def view_url(settings, record: AgentArtifactRecord | None) -> str | None:
    """The view link for an artifact, or None when it has no view or links are off."""
    if view_kind(record) is None or _expired(record):
        return None
    token = issue_view_token(settings, owner=record.owner, artifact_id=record.id)
    if token is None:
        return None
    return f"{settings.public_ui_origin.rstrip('/')}/v/{token}"


def _expired(record: AgentArtifactRecord) -> bool:
    now = utc_now()
    return (
        record.expires_at is not None and record.expires_at <= now
    ) or record.created_at + LINK_LIFETIME <= now


def resolve_view(
    token: str, *, settings=None, session_factory=None, consumer: str = "", document: bool = False
) -> View | None:
    """What a token shows, rechecked against whom it acts for and what it names."""
    settings = settings or get_settings()
    if token.startswith(EMBED_PREFIX):
        grant = read_embed(settings, token)
        return _embedded_panel(grant, session_factory, consumer, document) if grant else None
    named = read_view_token(settings, token)
    if named is None:
        return None
    owner, artifact_id = named
    principal = get_agent_principal(owner, session_factory=session_factory, auth_type="view")
    if principal is None or principal.tenant_id is None:
        return None
    with tenant_scope(principal.tenant_id):
        record = ArtifactStore(session_factory)._get(artifact_id, owner)
    kind = view_kind(record)
    if kind is None or _expired(record):
        return None
    return View(kind, record, replace(principal, scopes=[], things=frozenset()))


def _embedded_panel(grant: Embed, session_factory, consumer: str, document: bool) -> View | None:
    viewer = get_account_principal(grant.account_id, session_factory=session_factory)
    if (
        viewer is None
        or viewer.tenant_id != grant.tenant_id
        or "things:read" not in (viewer.scopes or ())
    ):
        return None
    opened = open_panel(
        viewer,
        grant.panel_id,
        session_factory=session_factory,
        consumer=consumer,
        version_id=grant.version_id,
        read_only=True,
    )
    if opened is None:
        return None
    with tenant_scope(grant.tenant_id), (session_factory or get_session_factory())() as session:
        version = session.get(PanelVersion, grant.version_id)
        if version is None:
            return None
        payload = None
        if document:
            try:
                payload = version.html, data_contents(session, version.data)
            except ValueError:
                return None
        return View(
            "panel",
            version,
            opened.principal,
            panel_id=grant.panel_id,
            title=version.title,
            capabilities=opened.capabilities,
            render_payload=payload,
        )
