from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from wotbot.auth import User, require_scopes
from wotbot.catalog.addressing import ThingInPath
from wotbot.core.api_dependencies import SessionDep
from wotbot.search.service import SearchQueryService

router = APIRouter(prefix="/api", tags=["search"])


@router.get("/things/search")
async def search_things(
    request: Request,
    session: SessionDep,
    q: str = Query(..., min_length=1),
    k: int = Query(default=5, ge=1, le=20),
    _user: User = Depends(require_scopes(["search:read"])),
) -> dict[str, Any]:
    return await SearchQueryService(
        session,
        request.app.state.search_service,
    ).search(query=q, k=k)


@router.get("/things/{thing_id:path}/index-status")
@router.get("/index-status/{thing_id:path}")
async def get_thing_index_status(
    thing_id: ThingInPath,
    request: Request,
    session: SessionDep,
    _user: User = Depends(require_scopes(["search:read"])),
) -> dict[str, Any]:
    return await SearchQueryService(
        session,
        request.app.state.search_service,
    ).get_index_status(thing_id)
