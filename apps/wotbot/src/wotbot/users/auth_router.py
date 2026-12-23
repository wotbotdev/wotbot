"""UI-server OIDC endpoints. The browser never receives an OIDC client secret."""

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import delete

from wotbot.core.api_dependencies import (
    SessionDep,
    require_internal_credential,
    verify_internal_api_key,
)
from wotbot.core.config import get_settings
from wotbot.tenants.routing import browser_route, routes
from wotbot.users.login import LOGIN_ATTEMPT_TTL, LoginError, destination, finish_login, start_login
from wotbot.users.models import UserSession
from wotbot.users.oidc import InvalidIdTokenError, OidcError
from wotbot.users.providers import ProviderId, provider_version, registry
from wotbot.users.store import hash_session_token

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    context: Literal["platform", "tenant"]
    tenant_id: ProviderId | None = None
    return_to: str = Field(default="/", max_length=2048)

    @model_validator(mode="after")
    def destination(self):
        if (self.context == "tenant") != bool(self.tenant_id):
            raise ValueError("Select exactly one sign-in destination")
        return self

    @field_validator("return_to")
    @classmethod
    def _relative_path(cls, value: str) -> str:
        if (
            not value.startswith("/")
            or value.startswith("//")
            or "\\" in value
            or any(ord(char) < 32 for char in value)
        ):
            raise ValueError("return_to must be a path on this site")
        return value


class CallbackRequest(BaseModel):
    code: str = Field(min_length=1, max_length=4096)
    state: str = Field(min_length=1, max_length=512)
    provider_id: ProviderId = "legacy"
    issuer: str | None = None


@router.get("/config")
def auth_config() -> dict[str, str]:
    return {"login": "oidc" if get_settings().sign_in_enabled else "none"}


@router.get("/routing", dependencies=[Depends(require_internal_credential)])
def routing():
    return routes()


@router.post("/login", dependencies=[Depends(verify_internal_api_key)])
def login(request: Request, body: LoginRequest, session: SessionDep) -> dict[str, Any]:
    if not get_settings().sign_in_enabled:
        raise HTTPException(404, "Sign-in is not configured")
    route = browser_route(request)
    if not route.permits(body.tenant_id):
        raise HTTPException(403, "Sign-in unavailable")
    try:
        client = destination(session, body.tenant_id)
        url, state = start_login(
            session, client, tenant_id=body.tenant_id, return_to=body.return_to, route=route
        )
    except LoginError as exc:
        raise HTTPException(exc.status, exc.detail) from exc
    except OidcError as exc:
        raise HTTPException(502, "The sign-in provider is unavailable") from exc
    return {
        "authorization_url": url,
        "state": state,
        "expires_in": int(LOGIN_ATTEMPT_TTL.total_seconds()),
    }


@router.post("/callback", dependencies=[Depends(verify_internal_api_key)])
def callback(request: Request, body: CallbackRequest, session: SessionDep) -> dict[str, Any]:
    try:
        return finish_login(session, route=browser_route(request), **body.model_dump())
    except LoginError as exc:
        raise HTTPException(exc.status, exc.detail) from exc
    except InvalidIdTokenError as exc:
        raise HTTPException(401, "The sign-in could not be verified") from exc
    except OidcError as exc:
        raise HTTPException(502, "The sign-in provider is unavailable") from exc


@router.post("/logout")
def logout(request: Request, session: SessionDep) -> dict[str, str | None]:
    token = request.headers.get("Authorization", "").removeprefix("Bearer ")
    route = browser_route(request, token=token)
    statement = delete(UserSession).where(
        UserSession.token_hash == hash_session_token(token),
        UserSession.ui_origin == route.origin,
    )
    if route.tenant_id:
        statement = statement.where(UserSession.tenant_id == route.tenant_id)
    row = session.scalar(statement.returning(UserSession))
    session.commit()
    if row is None:
        return {"logout_url": None}
    client = registry().get(row.provider_id)
    return {
        "logout_url": client.logout_url(ui_origin=route.origin, routed=route.tenant_id is not None)
        if client and row.provider_version == provider_version(client)
        else None
    }
