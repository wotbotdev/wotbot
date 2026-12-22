"""What a view link shows. Authenticated by the view token alone (``Bearer wbv_…``).

The UI's view page reads these and talks to the panel's Things through the
ordinary runtime routes with the same token.
"""

from __future__ import annotations

from contextlib import AsyncExitStack

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from wotbot.agent_api.models import AgentArtifactRecord
from wotbot.auth.dependencies import require_user
from wotbot.auth.models import User
from wotbot.clients.code_executor import CodeExecutorClient
from wotbot.core.settings import Settings
from wotbot.panels.render import wrap_panel_document
from wotbot.views.documents import plotly_document
from wotbot.views.service import View

router = APIRouter(prefix="/api/views", tags=["views"])

_PRIVATE = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def current_view(request: Request, user: User = Depends(require_user)) -> View:
    view = getattr(request.state, "view", None)
    if user.auth_type != "view" or not isinstance(view, View):
        raise HTTPException(403, "A view link is required")
    return view


@router.get("/current")
def describe(view: View = Depends(current_view)) -> dict:
    record = view.record
    described = {
        "kind": view.kind,
        "title": _title(view),
        "mimeType": record.media_type
        if isinstance(record, AgentArtifactRecord)
        else "application/vnd.wotbot.panel+json",
        "createdAt": record.created_at.isoformat(),
    }
    if view.kind == "panel":
        described["panel"] = {
            "id": view.panel_id,
            "capabilities": list(view.capabilities),
            "canOperate": "things:operate" in (view.principal.scopes or []),
        }
        if isinstance(record, AgentArtifactRecord):
            described["openUrl"] = record.artifact_metadata["descriptor"].get("panelUrl")
    return described


def _title(view: View) -> str:
    """The panel's title, else a chart's own title (exports are named by random file names), else the name."""
    if not isinstance(view.record, AgentArtifactRecord):
        return view.title
    return (
        view.title or _figure_title(view.record.artifact_metadata.get("figure")) or view.record.name
    )


def _figure_title(figure) -> str | None:
    title = (figure or {}).get("layout", {}).get("title") if isinstance(figure, dict) else None
    if isinstance(title, dict):
        title = title.get("text")
    return title.strip()[:200] or None if isinstance(title, str) else None


@router.get("/document")
def document(view: View = Depends(current_view)) -> HTMLResponse:
    """An authorized panel or chart for its isolated host."""
    if view.kind == "panel" and view.render_payload is not None:
        html, data = view.render_payload
        return HTMLResponse(
            wrap_panel_document(html, view.title, data=data),
            headers={**_PRIVATE, "X-WoTBot-Document": "panel"},
        )
    if view.kind != "plotly" or not isinstance(view.record, AgentArtifactRecord):
        raise HTTPException(404, "This view has no document")
    figure = view.record.artifact_metadata["figure"]
    return HTMLResponse(plotly_document(figure, title=_title(view)), headers=_PRIVATE)


@router.get("/content")
async def content(request: Request, view: View = Depends(current_view)) -> Response:
    """An image view's picture, streamed from the code executor."""
    if view.kind != "image" or not isinstance(view.record, AgentArtifactRecord):
        raise HTTPException(404, "This view has no picture")
    settings = getattr(request.app.state, "agent_settings", None) or Settings()
    stream = AsyncExitStack()
    try:
        upstream = await stream.enter_async_context(
            CodeExecutorClient(settings).stream_artifact(view.record.executor_artifact_id)
        )
    except httpx.HTTPError:
        await stream.aclose()
        raise HTTPException(503, "The picture is temporarily unavailable") from None
    if upstream.status_code != 200:
        await stream.aclose()
        raise HTTPException(410 if upstream.status_code == 404 else 502, "Picture unavailable")
    headers = {**_PRIVATE, "Content-Security-Policy": "sandbox; default-src 'none'"}
    if "content-length" in upstream.headers:
        headers["Content-Length"] = upstream.headers["content-length"]
    return StreamingResponse(
        upstream.aiter_bytes(),
        media_type=view.record.media_type,
        headers=headers,
        background=BackgroundTask(stream.aclose),
    )
