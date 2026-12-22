import asyncio
import time
from collections.abc import Awaitable, Callable

from fastapi import Depends, HTTPException, Request, status

from wotbot.auth.actor import OPERATOR, actor_for, bind_actor
from wotbot.auth.models import User
from wotbot.auth.providers import (
    credentials_still_valid,
    get_current_user,
    get_session_user_from_token,
)
from wotbot.tenants.audit import denied
from wotbot.tenants.binding import (
    TENANT_HEADER,
    bind_principal_tenant,
)
from wotbot.tenants.policy import authorize_request
from wotbot.tenants.routing import browser_route
from wotbot.users.store import SESSION_TOKEN_PREFIX


async def require_identity(
    request: Request, current_user: User | None = Depends(get_current_user)
) -> User:
    if current_user is None:
        raise HTTPException(401, "Authentication required")
    if request.headers.get(TENANT_HEADER) and current_user.auth_type != "development":
        if "platform:manage" in (current_user.scopes or []):
            await asyncio.to_thread(denied, request, current_user, "workspace.select")
        raise HTTPException(403, "Tenant selection is only available to the development UI")
    bind_principal_tenant(current_user)
    bind_actor(actor_for(current_user))
    if current_user.auth_type != "service" and not is_platform(current_user):
        await authorize_request(request)
        if current_user.auth_type == "run_token":
            from wotbot.tenants.policy import current_policy

            current_policy().require("code_execution")
    return current_user


def is_platform(user: User) -> bool:
    return user.tenant_id is None and "platform:manage" in (user.scopes or [])


async def require_platform(request: Request, user: User = Depends(require_identity)) -> User:
    if not is_platform(user):
        await asyncio.to_thread(denied, request, user, "platform.access")
        raise HTTPException(403, "Platform management required")
    return user


async def require_user(request: Request, user: User = Depends(require_identity)) -> User:
    if is_platform(user):
        await asyncio.to_thread(denied, request, user, "workspace.access")
        raise HTTPException(403, "Platform identities cannot enter a tenant workspace")
    return user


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
    """Authenticate a browser session or the internal UI in development mode."""
    from wotbot.core.api_dependencies import verify_internal_api_key_in_tenant
    from wotbot.tenants.context import bind_platform

    header = request.headers.get("Authorization", "")
    token = header[7:] if header.startswith("Bearer ") else ""
    if not token.startswith(SESSION_TOKEN_PREFIX):
        settings = getattr(request.app.state, "settings", None)
        if settings and getattr(settings, "sign_in_enabled", False):
            raise HTTPException(401, "Sign-in required")
        verify_internal_api_key_in_tenant(request)
        if scope == "platform:manage":
            bind_platform()
        else:
            if settings is not None and not request.headers.get(TENANT_HEADER):
                raise HTTPException(403, "Enter a tenant first")
            bind_actor(OPERATOR)
            await authorize_request(request)
        return None

    session_factory = getattr(request.app.state, "orm_session_factory", None)
    user = await asyncio.to_thread(
        get_session_user_from_token,
        token,
        session_factory=session_factory,
        route=browser_route(request, token=token),
    )
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired")
    if request.headers.get(TENANT_HEADER) or scope not in (user.scopes or []):
        if scope == "platform:manage" or is_platform(user):
            await asyncio.to_thread(
                denied,
                request,
                user,
                "platform.access" if scope == "platform:manage" else "workspace.access",
            )
        raise HTTPException(403, "Access denied")
    bind_principal_tenant(user)
    bind_actor(actor_for(user))
    if not is_platform(user):
        await authorize_request(request)
    return user


def stream_guard(request: Request, *, every: float = 60.0) -> Callable[[], Awaitable[bool]]:
    """Asked before each part of a long response: may this caller still have it?

    The credentials are checked when a request arrives. A stream may stay open
    long after its session has ended, so it has to ask again.
    """
    checked = time.monotonic()

    async def allowed() -> bool:
        nonlocal checked
        if time.monotonic() - checked < every:
            return True
        checked = time.monotonic()
        return await asyncio.to_thread(credentials_still_valid, request)

    return allowed


def ui_caller(scope: str) -> Callable[[Request], Awaitable[User | None]]:
    """``authorize_ui_caller`` for one scope; usable as an async FastAPI dependency."""

    async def _authorize(request: Request) -> User | None:
        return await authorize_ui_caller(request, scope)

    return _authorize
