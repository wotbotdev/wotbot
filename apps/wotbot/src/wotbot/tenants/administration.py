"""Platform-only operations. Tenant administrators are the only tenant accounts visible here."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from wotbot.api_keys.models import ApiKey
from wotbot.api_keys.router import _serialize_api_key
from wotbot.api_keys.store import create_api_key, hash_api_key
from wotbot.auth.dependencies import require_platform
from wotbot.auth.models import User
from wotbot.core.api_dependencies import SessionDep, require_internal_credential
from wotbot.core.config import get_settings
from wotbot.core.time import utc_now
from wotbot.tenants.audit import PlatformAudit, audit
from wotbot.tenants.context import tenant_scope
from wotbot.tenants.models import Tenant
from wotbot.users.models import UserAccount, to_record
from wotbot.users.router import _serialize
from wotbot.users.providers import registry, ProviderId
from wotbot.users.oidc import OidcError
from wotbot.users.login import start_login
from wotbot.users.store import reset_identity, create_user, delete_sessions_for, UserConflictError

router = APIRouter(tags=["platform"])
Platform = Annotated[User, Depends(require_platform)]


class Invite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=320)
    display_name: str = Field(default="", max_length=128)


class AdminUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str | None = Field(default=None, max_length=128)
    is_active: bool | None = None


def _tenant(session, tenant_id):
    tenant = session.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(404, "Tenant not found")
    return tenant


def invite(session, tenant_id, body, request, user):
    with tenant_scope(tenant_id):
        try:
            row = create_user(
                session, email=body.email, role="admin", display_name=body.display_name
            )
        except UserConflictError as exc:
            raise HTTPException(409, "This address is unavailable") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        audit(session, request, user, "admin.create", tenant_id, row.id)
        return _serialize(to_record(row))


@router.get("/tenants/{tenant_id}/admins")
def admins(tenant_id: str, session: SessionDep, user: Platform):
    _tenant(session, tenant_id)
    with tenant_scope(tenant_id):
        rows = session.scalars(
            select(UserAccount).where(UserAccount.role == "admin").order_by(UserAccount.email)
        )
        return {"items": [_serialize(to_record(row)) for row in rows]}


@router.post("/tenants/{tenant_id}/admins", status_code=201)
def add_admin(tenant_id: str, body: Invite, request: Request, session: SessionDep, user: Platform):
    _tenant(session, tenant_id)
    result = invite(session, tenant_id, body, request, user)
    session.commit()
    return result


def _admin(session, tenant_id, user_id):
    row = session.scalar(
        select(UserAccount)
        .where(
            UserAccount.id == user_id,
            UserAccount.tenant_id == tenant_id,
            UserAccount.role == "admin",
        )
        .with_for_update()
    )
    if not row:
        raise HTTPException(404, "Administrator not found")
    return row


@router.patch("/tenants/{tenant_id}/admins/{user_id}")
def edit_admin(
    tenant_id: str,
    user_id: str,
    body: AdminUpdate,
    request: Request,
    session: SessionDep,
    user: Platform,
):
    _tenant(session, tenant_id)
    with tenant_scope(tenant_id):
        row = _admin(session, tenant_id, user_id)
        if body.display_name is not None:
            row.display_name = body.display_name.strip()
        if body.is_active is not None:
            row.is_active = body.is_active
            if not row.is_active:
                delete_sessions_for(session, row.id)
        row.updated_at = utc_now()
        action = (
            "admin.update"
            if body.is_active is None
            else ("admin.activate" if body.is_active else "admin.deactivate")
        )
        audit(session, request, user, action, tenant_id, row.id)
        session.commit()
        return _serialize(to_record(row))


@router.delete("/tenants/{tenant_id}/admins/{user_id}", status_code=204)
def remove_admin(
    tenant_id: str, user_id: str, request: Request, session: SessionDep, user: Platform
):
    _tenant(session, tenant_id)
    with tenant_scope(tenant_id):
        row = _admin(session, tenant_id, user_id)
        session.delete(row)
        audit(session, request, user, "admin.delete", tenant_id, user_id)
        session.commit()
    return Response(status_code=204)


class PlatformKey(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=128)
    expires_at: datetime | None = None


@router.get("/platform/keys")
def keys(session: SessionDep, user: Platform):
    rows = session.scalars(
        select(ApiKey)
        .where(ApiKey.tenant_id.is_(None), ApiKey.is_active.is_(True))
        .order_by(ApiKey.created_at.desc())
    )
    bootstrap = hash_api_key(get_settings().init_admin_token or "")
    return {
        "items": [
            {
                **_serialize_api_key(row),
                "bootstrap": row.key_hash == bootstrap,
                "key_prefix": ""
                if row.name == "Init Admin Token" or row.key_hash == bootstrap
                else row.key_prefix,
            }
            for row in rows
        ]
    }


@router.post("/platform/keys", status_code=201)
def add_key(body: PlatformKey, request: Request, session: SessionDep, user: Platform):
    record, token = create_api_key(
        session,
        user.user_id,
        body.name,
        ["platform:manage"],
        body.expires_at,
        tenant_id=None,
        owner_user_id=user.account_id,
        commit=False,
    )
    audit(session, request, user, "key.create", resource_id=record.id)
    session.commit()
    return {"key": _serialize_api_key(record), "raw_key": token}


@router.delete("/platform/keys/{key_id}", status_code=204)
def remove_key(key_id: str, request: Request, session: SessionDep, user: Platform):
    row = session.scalar(
        select(ApiKey)
        .where(ApiKey.id == key_id, ApiKey.tenant_id.is_(None), ApiKey.is_active.is_(True))
        .with_for_update()
    )
    if not row:
        raise HTTPException(404, "Platform key not found")
    if row.key_hash == hash_api_key(get_settings().init_admin_token or ""):
        raise HTTPException(409, "Rotate the bootstrap credential in deployment configuration")
    row.is_active = False
    row.updated_at = utc_now()
    audit(session, request, user, "key.revoke", resource_id=row.id)
    session.commit()
    return Response(status_code=204)


@router.get("/platform/audit-logs")
def logs(
    session: SessionDep,
    user: Platform,
    tenant_id: str | None = None,
    actor: str | None = None,
    action: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
):
    query = select(PlatformAudit)
    for col, value in (
        (PlatformAudit.tenant_id, tenant_id),
        (PlatformAudit.action, action),
        (PlatformAudit.actor, actor),
    ):
        if value:
            query = query.where(col == value)
    if since:
        query = query.where(PlatformAudit.created_at >= since)
    if until:
        query = query.where(PlatformAudit.created_at < until)
    rows = list(
        session.scalars(
            query.order_by(PlatformAudit.created_at.desc(), PlatformAudit.id.desc())
            .offset(offset)
            .limit(limit + 1)
        )
    )
    return {"items": rows[:limit], "has_more": len(rows) > limit}


class Selection(BaseModel):
    tenant_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")


@router.post("/development/{operation}")
def development(operation: str, body: Selection, request: Request, session: SessionDep):
    settings = getattr(request.app.state, "settings", None) or get_settings()
    if settings.sign_in_enabled or operation not in ("enter", "leave"):
        raise HTTPException(403, "Development access is disabled")
    require_internal_credential(request)
    if operation == "enter" and _tenant(session, body.tenant_id).status != "active":
        raise HTTPException(403, "Tenant suspended")
    audit(session, request, User(user_id="development"), f"development.{operation}", body.tenant_id)
    session.commit()
    return {"ok": True}


@router.get("/platform/auth-providers")
def provider_list(session: SessionDep, user: Platform):
    settings = get_settings()
    assignments: dict[str, list[str]] = {}
    for tenant_id, name in session.execute(
        select(Tenant.id, Tenant.oidc_provider).order_by(Tenant.id)
    ):
        if name:
            assignments.setdefault(name, []).append(tenant_id)
    return {
        "enabled": settings.sign_in_enabled,
        "items": [
            {
                "id": name,
                "issuer": client.issuer,
                "callback": client.redirect_uri,
                "platform": name == settings.wotbot_platform_oidc_provider,
                "tenants": assignments.get(name, []),
            }
            for name, client in registry().items()
        ],
    }


@router.post("/platform/auth-providers/{provider_id}/test")
def test_provider(
    provider_id: ProviderId, session: SessionDep, user: Platform, interactive: bool = False
):
    client = registry().get(provider_id)
    if not client:
        raise HTTPException(404, "Unknown provider")
    try:
        if interactive:
            url, state = start_login(session, client, tenant_id=None, probe=True)
            return {"authorization_url": url, "state": state}
        # Many providers refuse a sign-in that asks for a scope they lack.
        return {"ok": True, "missing_scopes": client.test_connection()}
    except OidcError as exc:
        raise HTTPException(502, "Could not verify provider metadata or signing keys") from exc


@router.post("/tenants/{tenant_id}/admins/{user_id}/reset-identity", status_code=204)
def reset_admin(
    tenant_id: str, user_id: str, request: Request, session: SessionDep, user: Platform
):
    with tenant_scope(tenant_id):
        row = _admin(session, tenant_id, user_id)
        reset_identity(session, row)
        audit(session, request, user, "admin.reset_identity", tenant_id, user_id)
        session.commit()
    return Response(status_code=204)
