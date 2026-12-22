"""Which Things the current context may see, for services outside the database.

Postgres decides what a session sees: the active tenant's Things, and within
it those shared with the caller unless they manage Things (``catalog.sharing``).

The RDF service keeps every tenant's Things in one store (one named graph
per Thing). Callers pass it the IDs returned here, and it limits each query to
those graphs.
"""

from __future__ import annotations

from sqlalchemy import select

from wotbot.tenants.context import all_tenants_active, current_tenant_id


class ThingNotVisibleError(LookupError):
    """The Thing does not exist for the caller (other tenant, or not shared)."""


def require_visible_thing(thing_id: str) -> None:
    """Refuse to operate a Thing outside the active tenant.

    The WoT runtime resolves Things across all tenants with its service
    token, so callers must check visibility before forwarding a Thing ID.
    """
    from wotbot.auth.actor import current_actor

    actor = current_actor()
    if actor is not None and not actor.reaches(thing_id):
        raise ThingNotVisibleError(f"Thing '{thing_id}' was not found")
    if all_tenants_active():
        return

    from wotbot.catalog.models import Thing
    from wotbot.core.database import get_session_factory

    with get_session_factory()() as session:
        found = session.scalar(
            select(Thing.id).where(Thing.id == thing_id, Thing.tenant_id == current_tenant_id())
        )
    if found is None:
        raise ThingNotVisibleError(f"Thing '{thing_id}' was not found")


def visible_thing_ids() -> list[str] | None:
    """IDs of the Things the caller sees, or None when nothing is restricted."""
    if all_tenants_active():
        return None

    from wotbot.catalog.models import Thing
    from wotbot.core.database import get_session_factory

    with get_session_factory()() as session:
        return list(
            session.scalars(
                select(Thing.id)
                # Explicit on purpose: the ORM filter applies too, but this list
                # is the only thing standing between a query and other tenants.
                .where(Thing.tenant_id == current_tenant_id())
                .order_by(Thing.id)
            )
        )
