from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from wotbot.core.database import DatabaseConnection, get_session_factory


def get_db_connection(request: Request) -> Iterator[DatabaseConnection]:
    connection_pool = request.app.state.connection_pool
    with connection_pool.connection() as connection:
        yield connection


def get_db_session(request: Request) -> Iterator[Session]:
    session_factory = getattr(request.app.state, "orm_session_factory", None)
    if session_factory is None:
        session_factory = get_session_factory()

    with session_factory() as session:
        yield session


def verify_internal_api_key(request: Request) -> None:
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        return
    if not settings.internal_api_key:
        # Without sign-in the UI acts for everyone and the key is optional.
        # With sign-in, a request without a session must not act for the operator.
        if getattr(settings, "sign_in_enabled", False) or request.headers.get("authorization"):
            raise HTTPException(status_code=401, detail="Authentication required")
        return

    expected = f"Bearer {settings.internal_api_key}"
    if request.headers.get("authorization", "") != expected:
        raise HTTPException(status_code=401, detail="Invalid internal API key")


def require_internal_credential(request: Request) -> None:
    """Cross-tenant panel rendering and development access always require a key."""
    settings = getattr(request.app.state, "settings", None)
    if not settings or not settings.internal_api_key:
        raise HTTPException(401, "Internal UI credential required")
    verify_internal_api_key(request)


def verify_internal_api_key_in_tenant(request: Request) -> None:
    """Internal-key check for the chat routes, plus the UI's tenant choice.

    Call it directly inside an async handler (as the thread routes do), so the
    binding holds for the whole request, including a streamed graph run. As a
    sync dependency it would run in a worker thread and the binding would be lost.
    """
    from wotbot.tenants.binding import TENANT_HEADER, bind_selected_tenant
    from wotbot.tenants.context import InvalidTenantIdError

    verify_internal_api_key(request)
    selected = request.headers.get(TENANT_HEADER, "").strip()
    if selected:
        try:
            bind_selected_tenant(selected)
        except InvalidTenantIdError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc


DatabaseDep = Annotated[DatabaseConnection, Depends(get_db_connection)]
SessionDep = Annotated[Session, Depends(get_db_session)]
