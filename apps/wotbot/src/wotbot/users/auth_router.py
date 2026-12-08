"""Sign-in endpoints for the UI server (``/api/auth``).

The UI starts a login, sends the browser to the returned authorization URL,
and hands the provider's answer (``code`` and ``state``) back to ``callback``.
It keeps the returned session token in an HttpOnly cookie and sends it as the
bearer token of later requests. Starting and finishing a login requires the
internal API key, so only the UI server can mint sessions.
"""

from __future__ import annotations

import threading
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from wotbot.core.api_dependencies import SessionDep, verify_internal_api_key
from wotbot.core.config import get_settings
from wotbot.core.settings import Settings
from wotbot.users.login import LOGIN_ATTEMPT_TTL, LoginError, finish_login, start_login
from wotbot.users.oidc import InvalidIdTokenError, OidcClient, OidcError
from wotbot.users.store import SESSION_TOKEN_PREFIX, delete_session

router = APIRouter(prefix="/api/auth", tags=["auth"])

_client_lock = threading.Lock()
_client: tuple[Settings, OidcClient] | None = None


def get_oidc_client() -> OidcClient:
    """One client per settings object, so provider metadata and keys stay cached."""
    global _client
    settings = get_settings()
    with _client_lock:
        if _client is None or _client[0] is not settings:
            _client = (settings, OidcClient(settings))
        return _client[1]


class LoginRequest(BaseModel):
    return_to: str = Field(default="/", max_length=2048)

    @field_validator("return_to")
    @classmethod
    def _relative_path(cls, value: str) -> str:
        if not value.startswith("/") or value.startswith("//") or "\\" in value:
            raise ValueError("return_to must be a path on this site")
        return value


class CallbackRequest(BaseModel):
    code: str = Field(min_length=1, max_length=4096)
    state: str = Field(min_length=1, max_length=512)


@router.get("/config")
def auth_config(client: OidcClient = Depends(get_oidc_client)) -> dict[str, str]:
    return {"login": "oidc" if client.enabled else "none"}


@router.post("/login", dependencies=[Depends(verify_internal_api_key)])
def login(
    body: LoginRequest, session: SessionDep, client: OidcClient = Depends(get_oidc_client)
) -> dict[str, Any]:
    if not client.enabled:
        raise HTTPException(status_code=404, detail="Sign-in is not configured")
    try:
        url, state = start_login(session, client, return_to=body.return_to)
    except OidcError as exc:
        raise HTTPException(status_code=502, detail="The sign-in provider is unavailable") from exc
    return {
        "authorization_url": url,
        "state": state,
        "expires_in": int(LOGIN_ATTEMPT_TTL.total_seconds()),
    }


@router.post("/callback", dependencies=[Depends(verify_internal_api_key)])
def callback(
    body: CallbackRequest, session: SessionDep, client: OidcClient = Depends(get_oidc_client)
) -> dict[str, Any]:
    if not client.enabled:
        raise HTTPException(status_code=404, detail="Sign-in is not configured")
    try:
        completed = finish_login(session, client, get_settings(), code=body.code, state=body.state)
    except LoginError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    except InvalidIdTokenError as exc:
        raise HTTPException(status_code=401, detail="The sign-in could not be verified") from exc
    except OidcError as exc:
        raise HTTPException(status_code=502, detail="The sign-in provider is unavailable") from exc
    account = completed.account
    return {
        "session_token": completed.token,
        "expires_at": completed.expires_at.isoformat(),
        "return_to": completed.return_to,
        "user": {
            "id": account.id,
            "tenant_id": account.tenant_id,
            "email": account.email,
            "display_name": account.display_name,
            "role": account.role,
        },
    }


@router.post("/logout")
def logout(
    request: Request, session: SessionDep, client: OidcClient = Depends(get_oidc_client)
) -> dict[str, str | None]:
    """End the session in the bearer token; also returns the provider's logout URL."""
    header = request.headers.get("Authorization", "")
    token = header[7:] if header.startswith("Bearer ") else ""
    if token.startswith(SESSION_TOKEN_PREFIX):
        delete_session(session, token)
        session.commit()
    return {"logout_url": client.logout_url() if client.enabled else None}
