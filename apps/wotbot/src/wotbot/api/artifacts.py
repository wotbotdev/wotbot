"""Artifacts of code the agent ran (charts, files, generated interfaces), for the UI.

The UI asks wotbot rather than the code executor: executed code can reach the
executor's network, so the UI, which forwards requests with its own
credentials, stays off it.

An artifact belongs to the tenant it was made for; to others it does not exist.
"""

from __future__ import annotations

import asyncio
import re
from contextlib import AsyncExitStack

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response, StreamingResponse

from wotbot.auth.dependencies import ui_caller
from wotbot.clients.code_executor import CodeExecutorClient
from wotbot.core.api_dependencies import require_internal_credential
from wotbot.core.settings import Settings as AgentSettings
from wotbot.tenants import policy as tenant_policy
from wotbot.tenants.context import tenant_scope

router = APIRouter(prefix="/api", tags=["artifacts"])

_ARTIFACT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,199}$")
_PASSED_HEADERS = (
    "content-type",
    "content-disposition",
    "x-artifact-sha256",
    "x-artifact-expires-at",
)


def _settings(request: Request) -> AgentSettings:
    return getattr(request.app.state, "agent_settings", None) or AgentSettings()


@router.get("/artifacts/{artifact_id}", dependencies=[Depends(ui_caller("agent:invoke"))])
async def get_artifact(artifact_id: str, request: Request):
    if not _valid_id(artifact_id):
        return Response("Invalid artifact id", status_code=400)
    return await _stream_artifact(artifact_id, request)


@router.get("/internal/artifacts/{artifact_id}")
async def get_artifact_for_panel_host(artifact_id: str, request: Request):
    """Charts and generated interfaces, by their random ID alone.

    Only the isolated panel hosts may load them without a browser session: a
    panel host never carries one. Exported files need the session.
    """
    require_internal_credential(request)
    if not _valid_id(artifact_id):
        return Response("Invalid artifact id", status_code=400)
    try:
        owner = await CodeExecutorClient(_settings(request)).artifact_owner(artifact_id)
    except httpx.HTTPError:
        return Response("Code executor unavailable", status_code=502)
    if owner is None:
        return _not_found()
    policy = await asyncio.to_thread(
        tenant_policy.load_policy,
        owner,
        getattr(request.app.state, "orm_session_factory", None),
    )
    if not policy.allows():
        return _not_found()
    with tenant_scope(owner):
        return await _stream_artifact(artifact_id, request, documents_only=True)


def _valid_id(artifact_id: str) -> bool:
    return bool(_ARTIFACT_ID.match(artifact_id)) and ".." not in artifact_id


def _not_found(status: int = 404) -> Response:
    return Response("Artifact not found or expired", status_code=status)


async def _stream_artifact(
    artifact_id: str, request: Request, *, documents_only: bool = False
) -> Response:
    stream = AsyncExitStack()
    try:
        upstream = await stream.enter_async_context(
            CodeExecutorClient(_settings(request)).stream_artifact_view(artifact_id)
        )
    except Exception:
        await stream.aclose()
        return Response("Code executor unavailable", status_code=502)
    if upstream.status_code != 200:
        status = upstream.status_code if upstream.status_code in (400, 404, 410) else 502
        await stream.aclose()
        return _not_found(status)
    if documents_only and (
        not upstream.headers.get("content-type", "").startswith("text/html")
        or "content-disposition" in upstream.headers
    ):
        await stream.aclose()
        return _not_found()

    headers = {name: upstream.headers[name] for name in _PASSED_HEADERS if name in upstream.headers}
    headers["Cache-Control"] = "private, no-store"
    headers["X-Content-Type-Options"] = "nosniff"

    async def body():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await stream.aclose()

    return StreamingResponse(body(), headers=headers)
