import asyncio
from collections.abc import Awaitable, Callable

from fastapi import Depends, HTTPException, Request, status

from wotbot.auth.actor import OPERATOR, actor_for, bind_actor
from wotbot.auth.models import User
from wotbot.auth.providers import get_current_user, get_session_user_from_token
from wotbot.users.store import SESSION_TOKEN_PREFIX
from wotbot.tenants.binding import (
    TENANT_HEADER,
    bind_principal_tenant,
    bind_selected_tenant,
    may_select_tenant,
    tenant_exists,
)
from wotbot.tenants.context import InvalidTenantIdError


async def require_user(
    request: Request, current_user: User | None = Depends(get_current_user)
) -> User:
    # Async on purpose: FastAPI runs it in the request task, so the tenant and
    # actor bound here are inherited by the endpoint and by any thread it starts.
    # A sync dependency would run in a worker thread whose context is discarded.
    if current_user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    bind_principal_tenant(current_user)
    bind_actor(actor_for(current_user))
    selected = request.headers.get(TENANT_HEADER, "").strip()
    if selected:
        await _bind_selected(current_user, selected)
    return current_user


async def _bind_selected(user: User, tenant_id: str) -> None:
    if not may_select_tenant(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"{TENANT_HEADER} requires the platform:manage scope",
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


async def authorize_ui_caller(request: Request, scope: str) -> User | None:
    """Authorize a request to a route the UI server calls on someone's behalf.

    A session token means a signed-in user: it needs ``scope`` and acts in its
    tenant (platform admins may pick another, as with ``require_user``). The
    user is returned. Anything else must pass the internal API key check, as
    the UI server's own requests always did; then ``None`` is returned and the
    UI's tenant choice (``X-WoTBot-Tenant``) is honored.

    Call it directly in an async handler, or as an async dependency, so the
    tenant binding holds for the whole request.
    """
    from wotbot.core.api_dependencies import verify_internal_api_key_in_tenant

    header = request.headers.get("Authorization", "")
    token = header[7:] if header.startswith("Bearer ") else ""
    if not token.startswith(SESSION_TOKEN_PREFIX):
        verify_internal_api_key_in_tenant(request)
        bind_actor(OPERATOR)
        return None

    session_factory = getattr(request.app.state, "orm_session_factory", None)
    user = await asyncio.to_thread(
        get_session_user_from_token, token, session_factory=session_factory
    )
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired")
    if scope not in (user.scopes or []):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=f"Missing required scopes: {scope}"
        )
    bind_principal_tenant(user)
    bind_actor(actor_for(user))
    selected = request.headers.get(TENANT_HEADER, "").strip()
    if selected:
        await _bind_selected(user, selected)
    return user


def ui_caller(scope: str) -> Callable[[Request], Awaitable[User | None]]:
    """``authorize_ui_caller`` for one scope; usable as an async FastAPI dependency."""

    async def _authorize(request: Request) -> User | None:
        return await authorize_ui_caller(request, scope)

    return _authorize
