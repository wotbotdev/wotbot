"""Artifacts of code the agent ran (charts, files, generated interfaces), for the UI.

The UI asks wotbot rather than the code executor: executed code can reach the
executor's network, so the UI, which forwards requests with its own
credentials, stays off it.
"""

from __future__ import annotations

import re
from contextlib import AsyncExitStack

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response, StreamingResponse

from wotbot.auth.dependencies import ui_caller
from wotbot.clients.code_executor import CodeExecutorClient
from wotbot.core.settings import Settings as AgentSettings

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
    if not _ARTIFACT_ID.match(artifact_id) or ".." in artifact_id:
        return Response("Invalid artifact id", status_code=400)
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
        return Response("Artifact not found or expired", status_code=status)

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
