"""Code executor route handlers."""

import asyncio
import json
import uuid
from pathlib import Path

from fastapi import Depends, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse

from code_executor.api.app import app
from code_executor.api.dependencies import verify_api_key
from code_executor.file_artifacts import FileArtifacts
from code_executor.models import (
    ExecuteRequest,
    ExecuteResponse,
    UploadResponse,
    WebArtifactRequest,
    WebArtifactResponse,
)
from code_executor.utils import plotly_json_to_html


@app.post(
    "/execute", response_model=ExecuteResponse, dependencies=[Depends(verify_api_key)]
)
async def execute(req: ExecuteRequest, request: Request):
    pool = request.app.state.pool
    try:
        result = await pool.execute(
            req.session_id, req.code, wot_token=req.wot_token, owner=req.owner
        )
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    return ExecuteResponse(**result)


@app.post(
    "/web-artifacts",
    response_model=WebArtifactResponse,
    dependencies=[Depends(verify_api_key)],
)
async def store_web_artifact(req: WebArtifactRequest, request: Request):
    """Persist a generated HTML interface and return its artifact filename."""
    filename = f"{uuid.uuid4().hex}.html"
    store = FileArtifacts(request.app.state.settings)
    await asyncio.to_thread(
        store.store, filename, req.html.encode("utf-8"), owner=req.owner
    )

    return WebArtifactResponse(filename=filename)


@app.post(
    "/upload",
    response_model=UploadResponse,
    dependencies=[Depends(verify_api_key)],
)
async def upload_file(request: Request, file: UploadFile):
    """Store a data file (CSV, JSON, image, etc.) under a UUID filename.

    Use ``/artifacts/{filename}`` to retrieve it. Python code can open it in the
    artifacts directory only without ``ISOLATE_SESSIONS``: sessions that have
    their own users cannot read what the server stores.
    """
    # Preserve original extension
    ext = ""
    if file.filename and "." in file.filename:
        ext = "." + file.filename.rsplit(".", 1)[1]
    filename = f"{uuid.uuid4().hex}{ext}"

    content = await file.read()
    store = FileArtifacts(request.app.state.settings)
    try:
        await asyncio.to_thread(store.store, filename, content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid file name") from exc

    return UploadResponse(filename=filename, size_bytes=len(content))


def require_artifact_owner(
    filename: str, request: Request, x_artifact_owner: str | None = Header(None)
) -> None:
    """Treat an artifact of another owner than the one named as missing.

    Callers that may read any artifact name no owner.
    """
    if x_artifact_owner is None:
        return
    try:
        owner = FileArtifacts(request.app.state.settings).owner(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid artifact id") from exc
    if owner != x_artifact_owner:
        raise HTTPException(status_code=404, detail="Artifact not found or expired")


_READ_ARTIFACT = [Depends(verify_api_key), Depends(require_artifact_owner)]


@app.get("/artifacts/{filename}", dependencies=_READ_ARTIFACT)
async def get_artifact(filename: str, request: Request):
    """Serve an artifact file (PNG image, Plotly HTML from JSON, or HTML interface)."""
    settings = request.app.state.settings

    # Prevent path traversal
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")

    try:
        store = FileArtifacts(settings)
        filepath = str(store.path(filename))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid artifact id") from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404, detail="Artifact not found or expired"
        ) from exc
    if (store.root / ".manifests" / filename).is_file():
        return await get_artifact_content(filename, request)

    if filename.endswith(".png"):
        return FileResponse(filepath, media_type="image/png")

    if filename.endswith(".html"):
        content = await asyncio.to_thread(Path(filepath).read_text, encoding="utf-8")
        return HTMLResponse(content=content)

    if filename.endswith(".json"):
        content = await asyncio.to_thread(Path(filepath).read_text, encoding="utf-8")
        fig_json = json.loads(content)
        html = plotly_json_to_html(fig_json)
        return HTMLResponse(content=html)

    return FileResponse(filepath)


@app.get("/artifacts/{filename}/owner", dependencies=[Depends(verify_api_key)])
async def get_artifact_owner(filename: str, request: Request):
    """Whose artifact this is, for callers that hold only its ID."""
    store = FileArtifacts(request.app.state.settings)
    try:
        store.path(filename)
        return {"owner": store.owner(filename)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid artifact id") from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404, detail="Artifact not found or expired"
        ) from exc


@app.get("/artifacts/{filename}/metadata", dependencies=_READ_ARTIFACT)
async def get_artifact_metadata(filename: str, request: Request):
    try:
        return FileArtifacts(request.app.state.settings).describe(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid artifact id") from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404, detail="Artifact not found or expired"
        ) from exc


@app.get("/artifacts/{filename}/content", dependencies=_READ_ARTIFACT)
async def get_artifact_content(filename: str, request: Request):
    metadata = await get_artifact_metadata(filename, request)
    store = FileArtifacts(request.app.state.settings)
    try:
        path = store.path(filename)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404, detail="Artifact not found or expired"
        ) from exc
    return FileResponse(
        path,
        media_type=metadata["mime_type"],
        filename=metadata["filename"],
        headers={
            "X-Artifact-SHA256": metadata["sha256"],
            "X-Artifact-Expires-At": metadata["expires_at"],
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.delete("/sessions/{session_id}", dependencies=[Depends(verify_api_key)])
async def delete_session(session_id: str, request: Request):
    pool = request.app.state.pool
    await pool.shutdown(session_id)
    return {"ok": True}


@app.get("/health")
async def health(request: Request):
    pool = request.app.state.pool
    return {"status": "ok", "active_sessions": pool.active_count}
