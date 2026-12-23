"""Code executor route handlers."""

from fastapi import Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse

from code_executor.api.app import app
from code_executor.api.dependencies import verify_api_key
from code_executor.file_artifacts import FileArtifacts
from code_executor.models import (
    ExecuteRequest,
    ExecuteResponse,
)
from code_executor.runner import NotStartedError


@app.post(
    "/execute", response_model=ExecuteResponse, dependencies=[Depends(verify_api_key)]
)
async def execute(req: ExecuteRequest, request: Request):
    try:
        result = await request.app.state.runner.execute(
            req.session_id,
            req.code,
            wot_token=req.wot_token,
            owner=req.owner,
            timeout_seconds=req.timeout_seconds,
            nesting=req.nesting,
            abandoned=request.is_disconnected,
        )
    except NotStartedError as e:
        # Not a 5xx: callers take those to mean that the code may have run.
        raise HTTPException(status_code=429, detail=str(e)) from e
    return ExecuteResponse(**result)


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
    await request.app.state.runner.delete_session(session_id)
    return {"ok": True}


@app.get("/health")
async def health(request: Request):
    return {"status": "ok", "active_runs": request.app.state.runner.active_count}
