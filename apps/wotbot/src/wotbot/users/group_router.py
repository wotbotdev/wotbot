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
    link_group,
    link_group_admins,
    list_groups,
    remove_member,
    rename_group,
    set_group_admin,
)
from wotbot.users.store import get_user

router = APIRouter(prefix="/api/groups", tags=["groups"])
_MANAGE = require_scopes(["users:manage", "things:write"])


class CreateGroupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    # Fill the group from this group of the sign-in provider.
    login_group: str | None = None


class UpdateGroupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    # null: the group is filled by hand again.
    login_group: str | None = None
    # Its people administer the group. null: its admins are chosen by hand again.
    admin_login_group: str | None = None


def _serialize(record: GroupRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "name": record.name,
        "login_group": record.login_group,
        "admin_login_group": record.admin_login_group,
        "members": record.members,
        "admins": record.admins,
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
    }


def _group(session, group_id: str) -> UserGroup:
    group = get_group(session, group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    return group


def _filled_by_hand(session, group_id: str) -> None:
    group = _group(session, group_id)
    if group.login_group is not None:
        raise HTTPException(
            status_code=409,
            detail=f"The members of this group come from the login group {group.login_group}",
        )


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
    body: CreateGroupRequest, session: SessionDep, _caller: User = Depends(_MANAGE)
) -> dict[str, Any]:
    try:
        group_id = create_group(session, name=body.name, login_group=body.login_group).id
    except ValueError as exc:
        raise _refused(exc) from exc
    session.commit()
    return _record(session, group_id)


@router.patch("/{group_id}")
def update_group_route(
    group_id: str, body: UpdateGroupRequest, session: SessionDep, _caller: User = Depends(_MANAGE)
) -> dict[str, Any]:
    group = _group(session, group_id)
    try:
        if body.name is not None:
            rename_group(session, group, body.name)
        if "login_group" in body.model_fields_set:
            link_group(session, group, body.login_group)
        if "admin_login_group" in body.model_fields_set:
            link_group_admins(session, group, body.admin_login_group)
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
    _filled_by_hand(session, group_id)
    if get_user(session, user_id) is None:
        raise HTTPException(status_code=404, detail="User not found")
    add_member(session, group_id, user_id)
    session.commit()
    return Response(status_code=204)


@router.delete("/{group_id}/members/{user_id}", status_code=204)
def remove_member_route(
    group_id: str, user_id: str, session: SessionDep, _caller: User = Depends(_MANAGE)
) -> Response:
    _filled_by_hand(session, group_id)
    if not remove_member(session, group_id, user_id):
        raise HTTPException(status_code=404, detail="This person is not in the group")
    session.commit()
    return Response(status_code=204)


def _change_admin(session, group_id: str, user_id: str, is_admin: bool) -> Response:
    group = _group(session, group_id)
    if group.admin_login_group is not None:
        raise HTTPException(
            status_code=409,
            detail=f"The admins of this group come from the login group {group.admin_login_group}",
        )
    if not set_group_admin(session, group_id, user_id, is_admin):
        raise HTTPException(status_code=404, detail="This person is not in the group")
    session.commit()
    return Response(status_code=204)


@router.put("/{group_id}/admins/{user_id}", status_code=204)
def add_admin_route(
    group_id: str, user_id: str, session: SessionDep, _caller: User = Depends(_MANAGE)
) -> Response:
    """Let a member manage the Things that belong to the group."""
    return _change_admin(session, group_id, user_id, True)


@router.delete("/{group_id}/admins/{user_id}", status_code=204)
def remove_admin_route(
    group_id: str, user_id: str, session: SessionDep, _caller: User = Depends(_MANAGE)
) -> Response:
    return _change_admin(session, group_id, user_id, False)
