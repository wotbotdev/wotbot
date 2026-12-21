"""How a request names a Thing.

People, keys and the agent work in one tenant and use the Thing's own ID. The
WoT runtime and the virtual servient work for every tenant, where that ID is not
enough: they use internal IDs (``tenants.thing_ids``). A request of theirs about
one Thing is served in the tenant its internal ID names, like anyone's request
in that tenant. A plain ID is refused, as it could mean another tenant's Thing.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, HTTPException

from wotbot.auth import User, require_user
from wotbot.catalog.ids import decode_thing_id
from wotbot.catalog.models import ThingDocument
from wotbot.tenants.context import bind_tenant
from wotbot.tenants.thing_ids import parse_internal_thing_id, plain_thing_id


def is_service(user: User) -> bool:
    """Whether the caller is an internal service, which uses internal IDs."""
    return user.auth_type == "service"


def enter_thing(internal_id: str) -> str:
    """Enter the tenant of a Thing that a service names; returns the Thing's own ID.

    For the rest of the current task, so only in an async route or dependency.
    """
    parsed = parse_internal_thing_id(internal_id)
    if parsed is None:
        raise HTTPException(422, "Services name a Thing by its internal ID, which has its tenant")
    tenant_id, thing_id = parsed
    bind_tenant(tenant_id)
    return thing_id


# Async on purpose: a sync dependency runs in a copy of the context, and the
# tenant it enters would be forgotten.
async def _thing_in_path(thing_id: str, user: User = Depends(require_user)) -> str:
    decoded = decode_thing_id(thing_id)
    return enter_thing(decoded) if is_service(user) else decoded


# The Thing ID of a ``{thing_id}`` path, in the tenant that the route runs in.
ThingInPath = Annotated[str, Depends(_thing_in_path)]


def own_document(document: ThingDocument) -> ThingDocument:
    """A Thing Description that a service sends, with the Thing's own ID."""
    return {**document, "id": plain_thing_id(document.get("id"))}


def own_trigger_input(value: Any) -> Any:
    """What triggered a virtual Thing's event, naming the source by its own ID."""
    if not isinstance(value, dict) or "source_thing_id" not in value:
        return value
    return {**value, "source_thing_id": plain_thing_id(value["source_thing_id"])}
