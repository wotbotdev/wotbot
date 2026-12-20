from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from wotbot.api_keys.service import ApiKeyManagementService
from wotbot.auth import User, require_scopes
from wotbot.core.api_dependencies import SessionDep
from wotbot.core.scopes import API_KEY_SCOPES

router = APIRouter(prefix="/api", tags=["api-keys"])


class CreateApiKeyRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    scopes: list[str] = Field(..., min_length=1)
    expires_at: datetime | None = None
    # Defaults to the creating key's tenant.
    tenant_id: str | None = None


class ApiKeyResponse(BaseModel):
    id: str
    key_prefix: str
    name: str
    scopes: list[str]
    user_id: str
    created_at: datetime
    updated_at: datetime
    expires_at: datetime | None = None
    last_used_at: datetime | None = None
    is_active: bool
    tenant_id: str


class CreateApiKeyResponse(BaseModel):
    key: ApiKeyResponse
    raw_key: str


def _serialize_api_key(record) -> dict[str, Any]:
    return {
        "id": record.id,
        "key_prefix": record.key_prefix,
        "name": record.name,
        "scopes": record.scopes,
        "user_id": record.user_id,
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
        "expires_at": record.expires_at.isoformat() if record.expires_at else None,
        "last_used_at": record.last_used_at.isoformat() if record.last_used_at else None,
        "is_active": record.is_active,
        "tenant_id": record.tenant_id,
    }


@router.post("/keys", status_code=201)
def create_key(
    body: CreateApiKeyRequest,
    session: SessionDep,
    user: User = Depends(require_scopes(["keys:manage"])),
) -> dict[str, Any]:
    record, raw_key = ApiKeyManagementService(session).create_for_user(
        user=user,
        name=body.name,
        scopes=body.scopes,
        expires_at=body.expires_at,
        tenant_id=body.tenant_id,
    )

    return {
        "key": _serialize_api_key(record),
        "raw_key": raw_key,
    }


@router.get("/keys")
def list_keys(
    session: SessionDep,
    _user: User = Depends(require_scopes(["keys:manage"])),
) -> dict[str, Any]:
    records = ApiKeyManagementService(session).list()
    return {
        "items": [
            {
                **_serialize_api_key(record),
                "owner_email": record.owner_email,
                "is_paused": record.is_paused,
                "pauses_at": record.pauses_at.isoformat() if record.pauses_at else None,
            }
            for record in records
        ]
    }


@router.get("/keys/scopes")
def list_key_scopes(
    _user: User = Depends(require_scopes(["keys:manage"])),
) -> dict[str, list[str]]:
    return {"items": [s for s in API_KEY_SCOPES if s != "platform:manage"]}


@router.delete("/keys/{key_id}")
def revoke_key(
    key_id: str,
    session: SessionDep,
    _user: User = Depends(require_scopes(["keys:manage"])),
) -> dict[str, str]:
    ApiKeyManagementService(session).revoke(key_id)
    return {"id": key_id, "status": "revoked"}
