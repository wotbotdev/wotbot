"""Groups of the active tenant. Being in one gives access to the Things shared
with it, so managing groups takes the right to manage both users and Things."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict

from wotbot.auth import User, require_scopes
from wotbot.core.api_dependencies import SessionDep
from wotbot.users.groups import (
    GroupConflictError,
    GroupRecord,
    UserGroup,
    add_member,
    create_group,
    delete_group,
    get_group,
    list_groups,
    remove_member,
    rename_group,
)
from wotbot.users.store import get_user

router = APIRouter(prefix="/api/groups", tags=["groups"])
_MANAGE = require_scopes(["users:manage", "things:write"])


class GroupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str


def _serialize(record: GroupRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "name": record.name,
        "members": record.members,
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
    }


def _group(session, group_id: str) -> UserGroup:
    group = get_group(session, group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    return group


def _record(session, group_id: str) -> dict[str, Any]:
    return next(_serialize(record) for record in list_groups(session) if record.id == group_id)


def _refused(exc: ValueError) -> HTTPException:
    status = 409 if isinstance(exc, GroupConflictError) else 422
    return HTTPException(status_code=status, detail=str(exc))


@router.get("")
def list_groups_route(session: SessionDep, _caller: User = Depends(_MANAGE)) -> dict[str, Any]:
    return {"items": [_serialize(record) for record in list_groups(session)]}


@router.post("", status_code=201)
def create_group_route(
    body: GroupRequest, session: SessionDep, _caller: User = Depends(_MANAGE)
) -> dict[str, Any]:
    try:
        group_id = create_group(session, name=body.name).id
    except ValueError as exc:
        raise _refused(exc) from exc
    session.commit()
    return _record(session, group_id)


@router.patch("/{group_id}")
def update_group_route(
    group_id: str, body: GroupRequest, session: SessionDep, _caller: User = Depends(_MANAGE)
) -> dict[str, Any]:
    try:
        rename_group(session, _group(session, group_id), body.name)
    except ValueError as exc:
        raise _refused(exc) from exc
    session.commit()
    return _record(session, group_id)


@router.delete("/{group_id}", status_code=204)
def delete_group_route(
    group_id: str, session: SessionDep, _caller: User = Depends(_MANAGE)
) -> Response:
    if not delete_group(session, group_id):
        raise HTTPException(status_code=404, detail="Group not found")
    session.commit()
    return Response(status_code=204)


@router.put("/{group_id}/members/{user_id}", status_code=204)
def add_member_route(
    group_id: str, user_id: str, session: SessionDep, _caller: User = Depends(_MANAGE)
) -> Response:
    _group(session, group_id)
    if get_user(session, user_id) is None:
        raise HTTPException(status_code=404, detail="User not found")
    add_member(session, group_id, user_id)
    session.commit()
    return Response(status_code=204)


@router.delete("/{group_id}/members/{user_id}", status_code=204)
def remove_member_route(
    group_id: str, user_id: str, session: SessionDep, _caller: User = Depends(_MANAGE)
) -> Response:
    if not remove_member(session, group_id, user_id):
        raise HTTPException(status_code=404, detail="This person is not in the group")
    session.commit()
    return Response(status_code=204)
