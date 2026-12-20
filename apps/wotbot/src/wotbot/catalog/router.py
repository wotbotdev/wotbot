from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from wotbot.auth import User, require_scopes
from wotbot.catalog import serialize_thing, validate_document
from wotbot.catalog.addressing import ThingInPath, is_service, own_document
from wotbot.catalog.credentials.router import router as credentials_router
from wotbot.catalog.enrichment import (
    EnrichmentError,
    enrich_thing_document,
    load_enrichment_config,
)
from wotbot.catalog.models import Thing
from wotbot.catalog.sharing import Share, ThingShare, list_shares, replace_shares
from wotbot.catalog.service import (
    ThingCatalogQueryService,
    ThingCatalogWriteService,
)
from wotbot.core.api_dependencies import SessionDep
from wotbot.core.llm import make_llm
from wotbot.core.settings import Settings

router = APIRouter(prefix="/api", tags=["things"])


class ShareBody(BaseModel):
    # A person or a group; neither shares the Thing with everyone in the tenant.
    user_id: str | None = None
    group_id: str | None = None
    level: Literal["view", "use"]


class SharesBody(BaseModel):
    shares: list[ShareBody] = Field(default_factory=list)


def _share_view(share: ThingShare) -> dict[str, Any]:
    return {
        "user_id": share.user_id,
        "group_id": share.group_id,
        "level": share.level,
        "created_by": share.created_by,
        "created_at": share.created_at.isoformat() if share.created_at else None,
    }


def _require_thing(session: Any, thing_id: str) -> None:
    if session.scalar(select(Thing.id).where(Thing.id == thing_id)) is None:
        raise HTTPException(status_code=404, detail=f"Thing '{thing_id}' was not found")


@router.get("/things/{thing_id}/properties")
def list_thing_properties(
    thing_id: ThingInPath,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return ThingCatalogQueryService(session).list_affordances(
        thing_id,
        "properties",
    )


@router.get("/things/{thing_id}/properties/{name}")
def get_thing_property(
    thing_id: ThingInPath,
    name: str,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return ThingCatalogQueryService(session).get_affordance(
        thing_id,
        "properties",
        name,
    )


@router.get("/things/{thing_id}/actions")
def list_thing_actions(
    thing_id: ThingInPath,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return ThingCatalogQueryService(session).list_affordances(
        thing_id,
        "actions",
    )


@router.get("/things/{thing_id}/actions/{name}")
def get_thing_action(
    thing_id: ThingInPath,
    name: str,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return ThingCatalogQueryService(session).get_affordance(
        thing_id,
        "actions",
        name,
    )


@router.get("/things/{thing_id}/events")
def list_thing_events(
    thing_id: ThingInPath,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return ThingCatalogQueryService(session).list_affordances(
        thing_id,
        "events",
    )


@router.get("/things/{thing_id}/events/{name}")
def get_thing_event(
    thing_id: ThingInPath,
    name: str,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return ThingCatalogQueryService(session).get_affordance(
        thing_id,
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
    user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return ThingCatalogQueryService(session, internal=is_service(user)).list_owned_things(
        query=q,
        page=page,
        per_page=per_page,
        origin_kind=origin_kind.strip() or None,
    )


# Declared before /things/{thing_id:path}, which would otherwise match.
@router.get("/things/{thing_id:path}/shares")
def get_thing_shares(
    thing_id: ThingInPath,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:write"])),
) -> dict[str, Any]:
    """Who may view or use the Thing, besides those who may change Things."""
    _require_thing(session, thing_id)
    shares = list_shares(session, thing_id)
    return {"thing_id": thing_id, "shares": [_share_view(s) for s in shares]}


@router.put("/things/{thing_id:path}/shares")
def put_thing_shares(
    thing_id: ThingInPath,
    body: SharesBody,
    session: SessionDep,
    user: User = Depends(require_scopes(["things:write"])),
) -> dict[str, Any]:
    """Replace the Thing's shares: a user, a group or everyone (neither), to view or use it."""
    from wotbot.users.groups import UserGroup, unknown_ids
    from wotbot.users.models import UserAccount

    _require_thing(session, thing_id)
    grantees = [(share.user_id, share.group_id) for share in body.shares]
    if any(user_id is not None and group_id is not None for user_id, group_id in grantees):
        raise HTTPException(status_code=422, detail="A share is for a user or a group, not both")
    if len(set(grantees)) != len(grantees):
        raise HTTPException(
            status_code=422, detail="Each user, each group and everyone may appear once"
        )
    for kind, model, named in (
        ("users", UserAccount, {user_id for user_id, _ in grantees if user_id is not None}),
        ("groups", UserGroup, {group_id for _, group_id in grantees if group_id is not None}),
    ):
        unknown = unknown_ids(session, model, named)
        if unknown:
            raise HTTPException(
                status_code=422,
                detail=f"Unknown {kind} in this tenant: " + ", ".join(sorted(unknown)),
            )
    shares = replace_shares(
        session,
        thing_id,
        [Share(share.user_id, share.level, share.group_id) for share in body.shares],
        created_by=user.account_id or user.user_id,
    )
    session.commit()
    return {"thing_id": thing_id, "shares": [_share_view(s) for s in shares]}


@router.post("/things/{thing_id:path}/enrich")
async def enrich_owned_thing(
    thing_id: ThingInPath,
    request: Request,
    body: dict[str, Any] = Body(...),
    _user: User = Depends(require_scopes(["things:write"])),
) -> dict[str, Any]:
    document = body.get("document")
    if not isinstance(document, dict):
        raise HTTPException(status_code=422, detail="Body must include a document object")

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
    thing_id: ThingInPath,
    session: SessionDep,
    user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return ThingCatalogQueryService(session, internal=is_service(user)).get_owned_thing(thing_id)


def _from_service(session: Any, thing_id: str, document: dict[str, Any]) -> dict[str, Any]:
    """The document to store for a service: of an existing or a virtual Thing only.

    Otherwise the servient could bring back a Thing whose definition is gone.
    """
    from wotbot.virtual_things.db import VirtualThing

    if not any(
        session.scalar(select(model.id).where(model.id == thing_id))
        for model in (Thing, VirtualThing)
    ):
        raise HTTPException(
            status_code=422,
            detail="Services can only write existing Things or those of a virtual Thing definition",
        )
    return own_document(document)


@router.post("/things", status_code=201)
def create_owned_thing(
    session: SessionDep,
    document: dict[str, Any] = Body(...),
    user: User = Depends(require_scopes(["things:write"])),
) -> dict[str, Any]:
    if is_service(user):
        raise HTTPException(status_code=403, detail="Services write a Thing under its own address")
    record = ThingCatalogWriteService(session).create(validate_document(document))
    return serialize_thing(record, include_document=True)


@router.put("/things/{thing_id:path}")
def update_owned_thing(
    thing_id: ThingInPath,
    session: SessionDep,
    document: dict[str, Any] = Body(...),
    user: User = Depends(require_scopes(["things:write"])),
) -> dict[str, Any]:
    if is_service(user):
        document = _from_service(session, thing_id, document)
    record = ThingCatalogWriteService(session).update(thing_id, validate_document(document))
    return serialize_thing(record, include_document=True, internal=is_service(user))


@router.delete("/things/{thing_id:path}")
def delete_owned_thing(
    thing_id: ThingInPath,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:delete"])),
) -> dict[str, str]:
    ThingCatalogWriteService(session).delete(thing_id)
    return {"id": thing_id, "status": "deleted"}


router.include_router(credentials_router)
