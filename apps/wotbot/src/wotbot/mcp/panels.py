"""Read-only panel projections for the assistant profile."""

from sqlalchemy import select, tuple_

from wotbot.agent_api.models import AgentArtifactRecord
from wotbot.auth.actor import Actor
from wotbot.core.database import get_session_factory
from wotbot.panels.access import owned_by, sees_every_panel
from wotbot.panels.models import Panel, PanelVersion
from wotbot.views.service import view_url


def _visible(actor: Actor):
    latest = (
        select(PanelVersion.id)
        .where(PanelVersion.panel_id == Panel.id)
        .order_by(PanelVersion.version_number.desc())
        .limit(1)
        .scalar_subquery()
    )
    statement = select(
        Panel.id, Panel.title, Panel.created_at, Panel.updated_at, latest.label("version_id")
    )
    return statement if sees_every_panel(actor) else statement.where(owned_by(actor))


def _summary(row):
    return {
        "panelId": row.id,
        "title": row.title,
        "panelVersionId": row.version_id,
        "createdAt": row.created_at.isoformat(),
        "updatedAt": row.updated_at.isoformat(),
    }


def search_panels(actor: Actor, *, query, thing_id, before, limit):
    statement = _visible(actor)
    if query:
        statement = statement.where(Panel.title.icontains(query, autoescape=True))
    if thing_id:
        statement = statement.where(Panel.capabilities.contains([{"thingId": thing_id}]))
    if before:
        statement = statement.where(tuple_(Panel.updated_at, Panel.id) < before)
    statement = statement.order_by(Panel.updated_at.desc(), Panel.id.desc()).limit(limit + 1)
    with get_session_factory()() as session:
        rows = session.execute(statement).all()
        return [_summary(row) for row in rows[:limit]], len(rows) > limit


def get_panel(actor: Actor, panel_id: str, settings):
    with get_session_factory()() as session:
        row = session.execute(_visible(actor).where(Panel.id == panel_id)).one_or_none()
        if row is None:
            raise ValueError("Panel not found")
        result = _summary(row)
        result["panelUrl"] = f"{settings.public_ui_origin.rstrip('/')}/panels?panelId={row.id}"
        # The link shows the version returned here. Only reuse this key's own artifact,
        # even when another key belongs to the same person or an administrator.
        record = session.scalar(
            select(AgentArtifactRecord)
            .join(PanelVersion, PanelVersion.id == AgentArtifactRecord.panel_version_id)
            .where(PanelVersion.panel_id == row.id, AgentArtifactRecord.owner == actor.api_key_id)
            .order_by(AgentArtifactRecord.created_at.desc(), AgentArtifactRecord.id.desc())
            .limit(1)
        )
        if url := view_url(settings, record, version_id=row.version_id):
            result["viewUrl"] = url
        return result
