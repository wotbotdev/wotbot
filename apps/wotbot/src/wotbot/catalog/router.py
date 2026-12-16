from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from wotbot.auth import User, require_scopes
from wotbot.catalog import serialize_thing, validate_document
from wotbot.catalog.credentials.router import router as credentials_router
from wotbot.catalog.enrichment import (
    EnrichmentError,
    enrich_thing_document,
    load_enrichment_config,
)
from wotbot.catalog.ids import decode_thing_id
from wotbot.catalog.models import Thing
from wotbot.catalog.sharing import Share, ThingShare, list_shares, replace_shares
from wotbot.catalog.service import (
    ThingCatalogQueryService,
    ThingCatalogWriteService,
)
from wotbot.core.api_dependencies import SessionDep
from wotbot.core.llm import make_llm
from wotbot.core.settings import Settings
from wotbot.tenants.context import all_tenants_active, tenant_scope

router = APIRouter(prefix="/api", tags=["things"])


class ShareBody(BaseModel):
    # None shares the Thing with everyone in the tenant.
    user_id: str | None = None
    level: Literal["view", "use"]


class SharesBody(BaseModel):
    shares: list[ShareBody] = Field(default_factory=list)


def _share_view(share: ThingShare) -> dict[str, Any]:
    return {
        "user_id": share.user_id,
        "level": share.level,
        "created_by": share.created_by,
        "created_at": share.created_at.isoformat() if share.created_at else None,
    }


def _require_thing(session: Any, thing_id: str) -> None:
    if session.scalar(select(Thing.id).where(Thing.id == thing_id)) is None:
        raise HTTPException(status_code=404, detail=f"Thing '{thing_id}' was not found")


@router.get("/things/{thing_id}/properties")
def list_thing_properties(
    thing_id: str,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return ThingCatalogQueryService(session).list_affordances(
        decode_thing_id(thing_id),
        "properties",
    )


@router.get("/things/{thing_id}/properties/{name}")
def get_thing_property(
    thing_id: str,
    name: str,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return ThingCatalogQueryService(session).get_affordance(
        decode_thing_id(thing_id),
        "properties",
        name,
    )


@router.get("/things/{thing_id}/actions")
def list_thing_actions(
    thing_id: str,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return ThingCatalogQueryService(session).list_affordances(
        decode_thing_id(thing_id),
        "actions",
    )


@router.get("/things/{thing_id}/actions/{name}")
def get_thing_action(
    thing_id: str,
    name: str,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return ThingCatalogQueryService(session).get_affordance(
        decode_thing_id(thing_id),
        "actions",
        name,
    )


@router.get("/things/{thing_id}/events")
def list_thing_events(
    thing_id: str,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return ThingCatalogQueryService(session).list_affordances(
        decode_thing_id(thing_id),
        "events",
    )


@router.get("/things/{thing_id}/events/{name}")
def get_thing_event(
    thing_id: str,
    name: str,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return ThingCatalogQueryService(session).get_affordance(
        decode_thing_id(thing_id),
        "events",
        name,
    )


@router.get("/things")
def list_owned_things(
    session: SessionDep,
    q: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=25, ge=1, le=200),
    origin_kind: str = Query(default=""),
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return ThingCatalogQueryService(session).list_owned_things(
        query=q,
        page=page,
        per_page=per_page,
        origin_kind=origin_kind.strip() or None,
    )


# Declared before /things/{thing_id:path}, which would otherwise match.
@router.get("/things/{thing_id:path}/shares")
def get_thing_shares(
    thing_id: str,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:write"])),
) -> dict[str, Any]:
    """Who may view or use the Thing, besides those who may change Things."""
    decoded = decode_thing_id(thing_id)
    _require_thing(session, decoded)
    return {"thing_id": decoded, "shares": [_share_view(s) for s in list_shares(session, decoded)]}


@router.put("/things/{thing_id:path}/shares")
def put_thing_shares(
    thing_id: str,
    body: SharesBody,
    session: SessionDep,
    user: User = Depends(require_scopes(["things:write"])),
) -> dict[str, Any]:
    """Replace the Thing's shares: a user, or everyone (no user), to view or use it."""
    from wotbot.users.models import UserAccount

    decoded = decode_thing_id(thing_id)
    _require_thing(session, decoded)
    grantees = [share.user_id for share in body.shares]
    if len(set(grantees)) != len(grantees):
        raise HTTPException(status_code=422, detail="Each user, and everyone, may appear once")
    named = {grantee for grantee in grantees if grantee is not None}
    known = set(session.scalars(select(UserAccount.id).where(UserAccount.id.in_(named))))
    if named - known:
        raise HTTPException(
            status_code=422,
            detail="Unknown users in this tenant: " + ", ".join(sorted(named - known)),
        )
    shares = replace_shares(
        session,
        decoded,
        [Share(user_id=share.user_id, level=share.level) for share in body.shares],
        created_by=user.account_id or user.user_id,
    )
    session.commit()
    return {"thing_id": decoded, "shares": [_share_view(s) for s in shares]}


@router.post("/things/{thing_id:path}/enrich")
async def enrich_owned_thing(
    thing_id: str,
    request: Request,
    body: dict[str, Any] = Body(...),
    _user: User = Depends(require_scopes(["things:write"])),
) -> dict[str, Any]:
    document = body.get("document")
    if not isinstance(document, dict):
        raise HTTPException(status_code=422, detail="Body must include a document object")
    decode_thing_id(thing_id)

    settings = getattr(request.app.state, "settings", None)
    if not isinstance(settings, Settings):
        settings = Settings()

    config = load_enrichment_config(settings.thing_enrichment_config_path)
    from wotbot.tenants.profiles import tenant_settings

    llm = make_llm(tenant_settings(settings))
    try:
        result = await enrich_thing_document(
            document,
            config=config,
            llm=llm,
            max_repair_attempts=settings.thing_enrichment_max_repair_attempts,
        )
    except EnrichmentError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "message": str(exc),
                "errors": exc.errors,
                "shacl_findings": [finding.model_dump() for finding in exc.shacl_findings],
            },
        ) from exc

    return result.model_dump()


@router.get("/things/{thing_id:path}")
def get_owned_thing(
    thing_id: str,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return ThingCatalogQueryService(session).get_owned_thing(decode_thing_id(thing_id))


@contextmanager
def _in_owning_tenant(session: Any, thing_id: str) -> Iterator[None]:
    """Write a Thing in its own tenant, also for callers acting across tenants.

    Internal services (the virtual servient) read every tenant; their writes
    belong to the tenant of the existing Thing, or of the virtual Thing
    definition that produces it, never to the default tenant by accident.
    """
    if not all_tenants_active():
        yield
        return
    from wotbot.virtual_things.db import VirtualThing

    tenant_id = session.scalar(select(Thing.tenant_id).where(Thing.id == thing_id))
    if tenant_id is None:
        tenant_id = session.scalar(
            select(VirtualThing.tenant_id).where(VirtualThing.id == thing_id)
        )
    if tenant_id is None:
        raise HTTPException(
            status_code=422,
            detail="Acting across tenants, only existing Things or those of a virtual Thing "
            "definition can be written",
        )
    with tenant_scope(tenant_id):
        yield


@router.post("/things", status_code=201)
def create_owned_thing(
    session: SessionDep,
    document: dict[str, Any] = Body(...),
    _user: User = Depends(require_scopes(["things:write"])),
) -> dict[str, Any]:
    sanitized = validate_document(document)
    with _in_owning_tenant(session, str(sanitized.get("id") or "")):
        record = ThingCatalogWriteService(session).create(sanitized)
    return serialize_thing(record, include_document=True)


@router.put("/things/{thing_id:path}")
def update_owned_thing(
    thing_id: str,
    session: SessionDep,
    document: dict[str, Any] = Body(...),
    _user: User = Depends(require_scopes(["things:write"])),
) -> dict[str, Any]:
    sanitized = validate_document(document)
    decoded_thing_id = decode_thing_id(thing_id)
    with _in_owning_tenant(session, decoded_thing_id):
        record = ThingCatalogWriteService(session).update(decoded_thing_id, sanitized)
    return serialize_thing(record, include_document=True)


@router.delete("/things/{thing_id:path}")
def delete_owned_thing(
    thing_id: str,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:delete"])),
) -> dict[str, str]:
    decoded_thing_id = decode_thing_id(thing_id)
    with _in_owning_tenant(session, decoded_thing_id):
        ThingCatalogWriteService(session).delete(decoded_thing_id)
    return {"id": decoded_thing_id, "status": "deleted"}


router.include_router(credentials_router)
