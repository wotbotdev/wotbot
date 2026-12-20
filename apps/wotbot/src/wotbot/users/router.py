"""User management for tenant admins (``users:manage``), in the active tenant.

Admins add people by email; their first login with a verified matching email
binds the account. A join rule set by the platform can add people as well. Platform admins are not managed here: they are the
addresses in ``PLATFORM_ADMIN_EMAILS``.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response, Request
from pydantic import BaseModel, ConfigDict, Field

from wotbot.auth import User, require_scopes
from wotbot.core.api_dependencies import SessionDep
from wotbot.core.time import utc_now
from wotbot.users.models import UserAccount, UserRecord, to_record
from wotbot.users.store import (
    UserConflictError,
    create_user,
    delete_sessions_for,
    reset_identity,
    get_user,
    list_users,
)

router = APIRouter(prefix="/api", tags=["users"])
_MANAGE = require_scopes(["users:manage"])

AssignableRole = Literal["member", "admin"]


class CreateUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    role: AssignableRole = "member"
    display_name: str = Field(default="", max_length=128)


class UpdateUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: AssignableRole | None = None
    display_name: str | None = Field(default=None, max_length=128)
    is_active: bool | None = None


def _serialize(record: UserRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "tenant_id": record.tenant_id,
        "email": record.email,
        "display_name": record.display_name,
        "role": record.role,
        "is_active": record.is_active,
        "signed_in": record.signed_in,
        "joined_automatically": record.joined_automatically,
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
        "last_login_at": record.last_login_at.isoformat() if record.last_login_at else None,
        # Their API keys and jobs: paused now, or from when on without a sign-in.
        "is_paused": record.is_paused,
        "pauses_at": record.pauses_at.isoformat() if record.pauses_at else None,
    }


def _target(session, user_id: str, caller: User, *, changes_access: bool) -> UserAccount:
    row = get_user(session, user_id)
    if row is None:
        raise HTTPException(status_code=404, detail="User not found")
    if changes_access and caller.account_id == row.id:
        raise HTTPException(
            status_code=409,
            detail="You cannot change your own role, deactivate or delete yourself",
        )
    if row.role == "platform_admin":
        raise HTTPException(status_code=403, detail="Platform admins are managed by the platform")
    return row


@router.get("/users")
def list_users_route(session: SessionDep, _caller: User = Depends(_MANAGE)) -> dict[str, Any]:
    return {"items": [_serialize(record) for record in list_users(session)]}


@router.post("/users", status_code=201)
def create_user_route(
    body: CreateUserRequest, session: SessionDep, _caller: User = Depends(_MANAGE)
) -> dict[str, Any]:
    try:
        row = create_user(session, email=body.email, role=body.role, display_name=body.display_name)
    except UserConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    session.commit()
    return _serialize(to_record(row))


@router.patch("/users/{user_id}")
def update_user_route(
    user_id: str,
    body: UpdateUserRequest,
    session: SessionDep,
    caller: User = Depends(_MANAGE),
) -> dict[str, Any]:
    changes_access = body.role is not None or body.is_active is not None
    row = _target(session, user_id, caller, changes_access=changes_access)
    if body.role is not None and body.role != row.role:
        if row.role == "platform_admin":
            raise HTTPException(
                status_code=409, detail="Platform admins are set by PLATFORM_ADMIN_EMAILS"
            )
        row.role = body.role
    if body.display_name is not None:
        row.display_name = body.display_name.strip()
    if body.is_active is not None and body.is_active != row.is_active:
        row.is_active = body.is_active
        if not body.is_active:
            delete_sessions_for(session, row.id)
    row.updated_at = utc_now()
    session.commit()
    return _serialize(to_record(row))


@router.delete("/users/{user_id}", status_code=204)
def delete_user_route(
    user_id: str, session: SessionDep, caller: User = Depends(_MANAGE)
) -> Response:
    # Sessions and the user's API keys go with the account (foreign keys).
    row = _target(session, user_id, caller, changes_access=True)
    session.delete(row)
    session.commit()
    return Response(status_code=204)


@router.post("/users/{user_id}/reset-identity", status_code=204)
def reset_member(
    user_id: str, request: Request, session: SessionDep, caller: User = Depends(_MANAGE)
):
    from sqlalchemy import select
    from wotbot.tenants.audit import audit

    if caller.role != "admin" or caller.auth_type not in {"session", "development"}:
        raise HTTPException(403, "A tenant administrator is required")
    row = session.scalar(
        select(UserAccount)
        .where(UserAccount.id == user_id, UserAccount.role == "member")
        .with_for_update()
    )
    if not row:
        raise HTTPException(404, "Member not found")
    reset_identity(session, row)
    audit(session, request, caller, "member.reset_identity", row.tenant_id, row.id)
    session.commit()
    return Response(status_code=204)
