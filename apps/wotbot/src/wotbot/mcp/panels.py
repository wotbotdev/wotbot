"""Read-only panel projections for the assistant profile."""

from sqlalchemy import select, tuple_

from wotbot.auth.actor import Actor
from wotbot.core.database import get_session_factory
from wotbot.panels.access import sees_every_panel, visible_to
from wotbot.panels.links import panel_links
from wotbot.panels.models import Panel, PanelVersion
from wotbot.tenants.context import current_tenant_id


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
    return statement if sees_every_panel(actor) else statement.where(visible_to(actor))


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
        return {**_summary(row), **panel_links(settings, row.id, current_tenant_id())}
