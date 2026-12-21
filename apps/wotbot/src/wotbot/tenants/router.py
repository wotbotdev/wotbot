"""Tenant API.

``/api/tenants`` is platform administration across every tenant and needs
``platform:manage``. ``/api/tenant`` is the tenant the request acts in: any key
of that tenant may read it, and ``tenant:manage`` may change it.
"""

from __future__ import annotations

from typing import Any, Literal

from sqlalchemy import select
from anyio import from_thread
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StrictBool, field_validator

from wotbot.auth import User, require_scopes, require_user
from wotbot.auth.dependencies import require_platform
from wotbot.tenants.audit import audit
from wotbot.core.api_dependencies import SessionDep
from wotbot.threads.cleanup import close_code_sessions
from wotbot.core.config import get_settings
from wotbot.tenants.reconciliation import reconcile_tenant
from wotbot.tenants.context import InvalidTenantIdError, current_tenant_id
from wotbot.tenants.models import TenantRecord
from wotbot.tenants.policy import Feature
from wotbot.tenants.profiles import profiles
from wotbot.tenants.routing import routes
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

from wotbot.tenants import administration
from wotbot.users.claims import JoinRule
from wotbot.users.providers import ProviderId, registry

router = APIRouter(prefix="/api", tags=["tenants"])
router.include_router(administration.router)
_PLATFORM = require_platform
_OWN_TENANT = require_scopes(["tenant:manage"])
_PROMPT_MAX_LENGTH = 8000


class TenantBranding(BaseModel):
    """White-label settings the UI may apply for a tenant (reserved, not rendered yet).

    The values end up in the UI, so they are validated strictly: the logo must be
    an https URL and the color a plain hex value.
    """

    model_config = ConfigDict(extra="forbid")

    # Product name shown instead of "WoTBot".
    app_name: str | None = Field(default=None, min_length=1, max_length=64)
    logo_url: HttpUrl | None = None
    # Main UI color as #rrggbb.
    primary_color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")

    @field_validator("logo_url")
    @classmethod
    def _require_https(cls, value: HttpUrl | None) -> HttpUrl | None:
        if value is not None and value.scheme != "https":
            raise ValueError("logo_url must be an https URL")
        return value


def _branding(value: TenantBranding | None) -> dict[str, Any] | None:
    return None if value is None else value.model_dump(mode="json", exclude_none=True)


class AdminSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    oidc_provider: ProviderId | None = None
    # Who gets an account at their first sign-in; null for invited people only.
    join_rule: JoinRule | None = None
    inference_profile: str | None = None
    features: dict[Feature, StrictBool] = Field(default_factory=dict)

    @field_validator("inference_profile")
    @classmethod
    def known_profile(cls, name):
        if name is not None and name not in profiles():
            raise ValueError("Unknown inference profile")
        return name


def _join_rule(value: JoinRule | None) -> dict[str, str] | None:
    return None if value is None else value.model_dump()


class CreateTenantRequest(AdminSettings):
    administrator: administration.Invite | None = None
    id: str = Field(..., min_length=1, max_length=63)
    title: str = Field(..., min_length=1, max_length=255)
    description: str = Field(default="", max_length=2000)
    prompt_extra: str = Field(default="", max_length=_PROMPT_MAX_LENGTH)
    branding: TenantBranding | None = None


class UpdateTenantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    prompt_extra: str | None = Field(default=None, max_length=_PROMPT_MAX_LENGTH)
    # Replaces the stored branding as a whole; {} clears it.
    branding: TenantBranding | None = None


class AdminUpdate(UpdateTenantRequest, AdminSettings):
    status: Literal["active", "suspended"] | None = None


@router.get("/inference-profiles")
def list_profiles(_user: User = Depends(_PLATFORM)):
    return {
        "items": [
            {"name": name, "model": p.llm.model, "embedding_model": p.embeddings.model}
            for name, p in profiles().items()
        ]
    }


def _serialize(record: TenantRecord, *, admin: bool = True) -> dict[str, Any]:
    routing = routes() if admin else None
    return {
        "id": record.id,
        **({"login_url": routing.login_url(record.id)} if routing else {}),
        "features": record.features,
        "status": record.status,
        **(
            {
                "oidc_provider": record.oidc_provider,
                "join_rule": record.join_rule,
                "sync_pending": record.sync_pending,
                "inference_profile": record.inference_profile,
                "index_status": record.index_status,
            }
            if admin
            else {}
        ),
        "title": record.title,
        "description": record.description,
        "prompt_extra": record.prompt_extra,
        "branding": record.branding,
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
    }


@router.get("/tenants")
def list_tenant_records(session: SessionDep, _user: User = Depends(_PLATFORM)) -> dict[str, Any]:
    return {"items": [_serialize(record) for record in list_tenants(session)]}


@router.post("/tenants", status_code=201)
def create_tenant_record(
    body: CreateTenantRequest,
    request: Request,
    session: SessionDep,
    _user: User = Depends(_PLATFORM),
) -> dict[str, Any]:
    if get_settings().sign_in_enabled or body.oidc_provider is not None:
        if body.oidc_provider not in registry():
            raise HTTPException(422, "Choose a configured OIDC provider")
    try:
        record = create_tenant(
            session,
            tenant_id=body.id,
            oidc_provider=body.oidc_provider,
            join_rule=_join_rule(body.join_rule),
            features=body.features,
            inference_profile=body.inference_profile,
            title=body.title,
            description=body.description,
            prompt_extra=body.prompt_extra,
            branding=_branding(body.branding),
        )
        audit(session, request, _user, "tenant.create", record.id)
        if body.oidc_provider:
            audit(session, request, _user, "tenant.provider", record.id, body.oidc_provider)
        if body.join_rule:
            audit(session, request, _user, "tenant.join_rule", record.id)
        if body.administrator:
            administration.invite(session, record.id, body.administrator, request, _user)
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
    request: Request,
    body: AdminUpdate,
    session: SessionDep,
    _user: User = Depends(_PLATFORM),
) -> dict[str, Any]:
    if "oidc_provider" in body.model_fields_set and body.oidc_provider not in registry():
        raise HTTPException(422, "Choose a configured OIDC provider")
    if body.status == "suspended" and tenant_id == "default":
        raise HTTPException(422, "The default tenant cannot be suspended")
    record = update_tenant(
        session,
        tenant_id,
        status=body.status,
        oidc_provider=body.oidc_provider,
        features=body.features,
        inference_profile=body.inference_profile,
        assign_profile="inference_profile" in body.model_fields_set,
        join_rule=_join_rule(body.join_rule),
        assign_join_rule="join_rule" in body.model_fields_set,
        title=body.title,
        description=body.description,
        prompt_extra=body.prompt_extra,
        branding=_branding(body.branding),
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Tenant not found")
    if body.oidc_provider:
        audit(session, request, _user, "tenant.provider", tenant_id, body.oidc_provider)
    if "join_rule" in body.model_fields_set:
        audit(session, request, _user, "tenant.join_rule", tenant_id)
    if body.status:
        audit(
            session,
            request,
            _user,
            "tenant.suspend" if body.status == "suspended" else "tenant.activate",
            tenant_id,
        )
    if body.features:
        audit(session, request, _user, "tenant.features", tenant_id)
    if "inference_profile" in body.model_fields_set:
        audit(session, request, _user, "tenant.profile", tenant_id, record.inference_profile)
    if body.model_fields_set.intersection(UpdateTenantRequest.model_fields):
        audit(session, request, _user, "tenant.update", tenant_id)
    session.commit()
    invalidate_tenant_guidance(tenant_id)
    if record.sync_pending:
        from_thread.run(reconcile_tenant, request.app.state, tenant_id)
        session.expire_all()
        record = get_tenant(session, tenant_id) or record
    return _serialize(record)


@router.delete("/tenants/{tenant_id}", status_code=204)
def delete_tenant_record(
    tenant_id: str, request: Request, session: SessionDep, _user: User = Depends(_PLATFORM)
) -> Response:
    try:

        async def cleanup(ids: list[str]) -> None:
            state = request.app.state
            registry = getattr(state, "run_registry", None)
            if registry is not None:
                for thread_id in ids:
                    await registry.cancel_and_wait(thread_id)
            await close_code_sessions(getattr(state, "agent_settings", None) or get_settings(), ids)
            runtime = getattr(state, "agent_runtime", None)
            if runtime and runtime.subscriptions:
                await runtime.subscriptions.sweep()
            saver = getattr(state, "checkpointer", None)
            if saver is not None:
                for thread_id in ids:
                    await saver.adelete_thread(thread_id)

        deleted = delete_tenant(
            session, tenant_id, cleanup=lambda ids: from_thread.run(cleanup, ids)
        )
        if deleted:
            audit(session, request, _user, "tenant.delete", tenant_id)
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
    return _serialize(record, admin=False)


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
        branding=_branding(body.branding),
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Tenant not found")
    session.commit()
    invalidate_tenant_guidance(tenant_id)
    return _serialize(record, admin=False)


class ReassignJob(BaseModel):
    model_config = ConfigDict(extra="forbid")
    administrator_email: str | None = Field(default=None, max_length=320)


@router.post("/tenant/jobs/{job_id}/reassign")
def reassign_job(
    job_id: str,
    body: ReassignJob,
    request: Request,
    session: SessionDep,
    user: User = Depends(require_scopes(["jobs:manage"])),
):
    """Give an administrator a job without re-enabling or transferring its old threads.

    For jobs the upgrade left without an owner, and for jobs of API keys: those
    stop doing anything useful once their key is revoked or lacks a scope, and a
    key's scopes cannot be changed.
    """
    from wotbot.core.time import utc_now
    from wotbot.jobs.db import JobRecord
    from wotbot.users.models import UserAccount

    if user.role != "admin" or user.auth_type not in {"session", "development"}:
        raise HTTPException(403, "A tenant administrator is required")
    job = session.scalar(select(JobRecord).where(JobRecord.id == job_id).with_for_update())
    if not job:
        raise HTTPException(404, "Job not found")
    if not job.requires_reassignment:
        if job.owner_api_key_id is None:
            raise HTTPException(409, "This job does not require reassignment")
        # Pausing also ends its event subscription, which belongs to the key.
        if job.enabled or job.active_run_id:
            raise HTTPException(
                409, "Pause this job, and let its current run finish or cancel it, first"
            )
    target = UserAccount.id == user.account_id
    if user.auth_type == "development":
        target = UserAccount.email == (body.administrator_email or "").strip().lower()
    elif body.administrator_email:
        raise HTTPException(422, "Signed-in administrators may only take ownership themselves")
    admin = session.scalar(
        select(UserAccount)
        .where(target, UserAccount.is_active.is_(True), UserAccount.role == "admin")
        .with_for_update()
    )
    if not admin:
        raise HTTPException(404, "Active tenant administrator not found")
    job.owner_user_id = admin.id
    job.owner_api_key_id = None
    job.requires_reassignment = False
    job.last_error = None
    job.queue_revision += 1
    job.updated_at = utc_now()
    audit(session, request, user, "job.reassign", job.tenant_id, job.id)
    session.commit()
    return {"id": job.id, "enabled": False, "owner_user_id": admin.id}
