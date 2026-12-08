import asyncio

from fastapi import Depends, HTTPException, Request, status

from wotbot.auth.models import User
from wotbot.auth.providers import get_current_user
from wotbot.tenants.binding import (
    TENANT_HEADER,
    bind_principal_tenant,
    bind_selected_tenant,
    may_select_tenant,
    tenant_exists,
    tenants_enabled,
)
from wotbot.tenants.context import InvalidTenantIdError


async def require_user(
    request: Request, current_user: User | None = Depends(get_current_user)
) -> User:
    # Async on purpose: FastAPI runs it in the request task, so the tenant
    # bound here is inherited by the endpoint and by any thread it starts.
    # A sync dependency would run in a worker thread whose context is discarded.
    if current_user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    bind_principal_tenant(current_user)
    selected = request.headers.get(TENANT_HEADER, "").strip()
    if selected and tenants_enabled():
        await _bind_selected(current_user, selected)
    return current_user


async def _bind_selected(user: User, tenant_id: str) -> None:
    if not may_select_tenant(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"{TENANT_HEADER} requires the tenants:manage scope",
        )
    try:
        bind_selected_tenant(tenant_id)
    except InvalidTenantIdError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not await asyncio.to_thread(tenant_exists, tenant_id):
        raise HTTPException(status_code=404, detail=f"Tenant '{tenant_id}' not found")


def require_scopes(required: list[str]):
    def _check(user: User = Depends(require_user)) -> User:
        missing = set(required) - set(user.scopes or [])
        if missing:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required scopes: {', '.join(sorted(missing))}",
            )
        return user

    return _check


def require_service(allowed_services: list[str] | None = None):
    def _check(user: User = Depends(require_user)) -> User:
        if user.auth_type != "service" or not user.service_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Service authentication required",
            )
        if allowed_services is not None and user.service_id not in allowed_services:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Service is not allowed to access this endpoint",
            )
        return user

    return _check
