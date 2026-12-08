"""Tenant API.

``/api/tenants`` is platform administration across every tenant and needs
``platform:manage``. ``/api/tenant`` is the tenant the request acts in: any key
of that tenant may read it, and ``tenant:manage`` may change it.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from wotbot.auth import User, require_scopes, require_user
from wotbot.core.api_dependencies import SessionDep
from wotbot.tenants.context import InvalidTenantIdError, current_tenant_id
from wotbot.tenants.models import TenantRecord
from wotbot.tenants.prompting import invalidate_tenant_guidance
from wotbot.tenants.store import (
    TenantConflictError,
    TenantNotEmptyError,
    create_tenant,
    delete_tenant,
    get_tenant,
    list_tenants,
    update_tenant,
)

router = APIRouter(prefix="/api", tags=["tenants"])
_PLATFORM = require_scopes(["platform:manage"])
_OWN_TENANT = require_scopes(["tenant:manage"])
_PROMPT_MAX_LENGTH = 8000


class CreateTenantRequest(BaseModel):
    id: str = Field(..., min_length=1, max_length=63)
    title: str = Field(..., min_length=1, max_length=255)
    description: str = Field(default="", max_length=2000)
    prompt_extra: str = Field(default="", max_length=_PROMPT_MAX_LENGTH)


class UpdateTenantRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    prompt_extra: str | None = Field(default=None, max_length=_PROMPT_MAX_LENGTH)


def _serialize(record: TenantRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "title": record.title,
        "description": record.description,
        "prompt_extra": record.prompt_extra,
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
    }


@router.get("/tenants")
def list_tenant_records(session: SessionDep, _user: User = Depends(_PLATFORM)) -> dict[str, Any]:
    return {"items": [_serialize(record) for record in list_tenants(session)]}


@router.post("/tenants", status_code=201)
def create_tenant_record(
    body: CreateTenantRequest,
    session: SessionDep,
    _user: User = Depends(_PLATFORM),
) -> dict[str, Any]:
    try:
        record = create_tenant(
            session,
            tenant_id=body.id,
            title=body.title,
            description=body.description,
            prompt_extra=body.prompt_extra,
        )
        session.commit()
    except InvalidTenantIdError as exc:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except TenantConflictError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _serialize(record)


@router.get("/tenants/{tenant_id}")
def get_tenant_record(
    tenant_id: str, session: SessionDep, _user: User = Depends(_PLATFORM)
) -> dict[str, Any]:
    record = get_tenant(session, tenant_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return _serialize(record)


@router.patch("/tenants/{tenant_id}")
def update_tenant_record(
    tenant_id: str,
    body: UpdateTenantRequest,
    session: SessionDep,
    _user: User = Depends(_PLATFORM),
) -> dict[str, Any]:
    record = update_tenant(
        session,
        tenant_id,
        title=body.title,
        description=body.description,
        prompt_extra=body.prompt_extra,
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Tenant not found")
    session.commit()
    # Other processes (job worker, voice agent) pick the change up within the cache TTL.
    invalidate_tenant_guidance(tenant_id)
    return _serialize(record)


@router.delete("/tenants/{tenant_id}", status_code=204)
def delete_tenant_record(
    tenant_id: str, session: SessionDep, _user: User = Depends(_PLATFORM)
) -> Response:
    try:
        deleted = delete_tenant(session, tenant_id)
        session.commit()
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except TenantNotEmptyError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Tenant not found")
    invalidate_tenant_guidance(tenant_id)
    return Response(status_code=204)


@router.get("/tenant")
def get_own_tenant(session: SessionDep, _user: User = Depends(require_user)) -> dict[str, Any]:
    record = get_tenant(session, current_tenant_id())
    if record is None:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return _serialize(record)


@router.patch("/tenant")
def update_own_tenant(
    body: UpdateTenantRequest,
    session: SessionDep,
    _user: User = Depends(_OWN_TENANT),
) -> dict[str, Any]:
    tenant_id = current_tenant_id()
    record = update_tenant(
        session,
        tenant_id,
        title=body.title,
        description=body.description,
        prompt_extra=body.prompt_extra,
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Tenant not found")
    session.commit()
    invalidate_tenant_guidance(tenant_id)
    return _serialize(record)
