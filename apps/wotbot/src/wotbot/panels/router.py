from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field

from wotbot.auth import User, require_scopes
from wotbot.core.api_dependencies import SessionDep
from wotbot.panels.render import wrap_panel_document
from wotbot.panels.reports import get_report
from wotbot.panels.service import PanelService
from wotbot.panels.sharing import WantedShare, describe_sharing, replace_panel_shares
from wotbot.tenants.audit import audit
from wotbot.tenants.context import all_tenants_scope

router = APIRouter(prefix="/api", tags=["panels"])


class CreatePanelBody(BaseModel):
    title: str = ""
    html: str
    capabilities: list[dict[str, Any]] = Field(default_factory=list)
    source_thread_id: str | None = None
    data: dict[str, str] = Field(default_factory=dict)


class UpdatePanelBody(BaseModel):
    title: str | None = None
    html: str | None = None
    capabilities: list[dict[str, Any]] | None = None
    data: dict[str, str] | None = None


class PanelShareBody(BaseModel):
    """For a user, a group, or with neither for everyone in the tenant."""

    user_id: str | None = None
    group_id: str | None = None
    level: Literal["view", "use"]
    # The panel works for them without access to its Things of their own.
    include_things: bool = False


class PanelSharesBody(BaseModel):
    shares: list[PanelShareBody] = Field(default_factory=list, max_length=500)
    # The version whose Things and operations the shares are to include.
    version_id: str | None = None
    # Extend shares that include Things to what the panel does by now.
    approve_changes: bool = False


@router.get("/panel-validation/{report_id}")
def validation_report(
    report_id: str,
    session: SessionDep,
    response: Response,
    _user: User = Depends(require_scopes(["things:read"])),
):
    row = get_report(session, report_id)
    response.headers["Cache-Control"] = "private, no-store"
    return {
        **row.report,
        "title": row.title,
        "document_sha256": row.document_sha256,
        "created_at": row.created_at.isoformat(),
    }


@router.get("/panel-validation/{report_id}/screenshot")
def validation_screenshot(
    report_id: str,
    session: SessionDep,
    viewport: Literal["normal", "narrow"] = "normal",
    _user: User = Depends(require_scopes(["things:read"])),
):
    row = get_report(session, report_id)
    screenshot = row.narrow_screenshot if viewport == "narrow" else row.screenshot
    if screenshot is None:
        raise HTTPException(status_code=404, detail="No screenshot captured for this attempt")
    return Response(
        screenshot,
        media_type="image/png",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/panels")
def list_panels(
    session: SessionDep,
    request: Request,
    response: Response,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    if hasattr(request.state, "delegated_expiry"):
        response.headers["Cache-Control"] = "private, no-store"
        return PanelService(session).list_panels(summary=True)
    return PanelService(session).list_panels()


class EmbedBody(BaseModel):
    panel_id: str = Field(min_length=1, max_length=128)
    token: str | None = Field(default=None, max_length=256)


@router.post("/panels/embed")
def embed_panel(
    body: EmbedBody,
    request: Request,
    response: Response,
    session: SessionDep,
    user: User = Depends(require_scopes(["things:read"])),
):
    """Open or renew one read-only frame from the authenticated host application."""
    from wotbot.views.embeds import open_embed

    expiry = getattr(request.state, "delegated_expiry", None)
    if not expiry or not user.account_id:
        raise HTTPException(403, "Delegated sign-in required")
    response.headers["Cache-Control"] = "private, no-store"
    return open_embed(session, user, body.panel_id, body.token, expiry)


@router.post("/panels")
def create_panel(
    session: SessionDep,
    body: CreatePanelBody = Body(...),
    _user: User = Depends(require_scopes(["things:write"])),
) -> dict[str, Any]:
    return PanelService(session).create_panel(
        title=body.title,
        html=body.html,
        capabilities=body.capabilities,
        source_thread_id=body.source_thread_id,
        data=body.data,
    )


@router.get("/panels/{panel_id}")
def get_panel(
    panel_id: str,
    session: SessionDep,
    include_html: bool = False,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return PanelService(session).get_panel(panel_id, include_html=include_html)


def _shares_panels(user: User = Depends(require_scopes(["things:read"]))) -> User:
    """People share their panels; keys only if they may change every Thing."""
    if user.auth_type not in {"session", "development"} and "things:write" not in (
        user.scopes or []
    ):
        raise HTTPException(403, "Sign in to share panels")
    return user


@router.get("/panels/{panel_id}/shares")
def get_panel_shares(
    panel_id: str, session: SessionDep, _user: User = Depends(_shares_panels)
) -> dict[str, Any]:
    """Who may open the panel, who could, and which Things it would open up."""
    panels = PanelService(session)
    panel = panels.for_change(panel_id, lock=False)
    return describe_sharing(session, panel, panels.latest_version_id(panel_id))


@router.put("/panels/{panel_id}/shares")
def put_panel_shares(
    panel_id: str,
    body: PanelSharesBody,
    request: Request,
    session: SessionDep,
    user: User = Depends(_shares_panels),
) -> dict[str, Any]:
    """Replace the panel's shares; an empty list shares it with nobody."""
    panels = PanelService(session)
    panel = panels.for_change(panel_id)
    version_id = panels.latest_version_id(panel_id)
    # Nobody approves Things that the panel got after they looked.
    if any(share.include_things for share in body.shares) and body.version_id != version_id:
        raise HTTPException(409, "The panel has changed. Look at what it does again.")
    replace_panel_shares(
        session,
        panel,
        [WantedShare(**share.model_dump()) for share in body.shares],
        approve_changes=body.approve_changes,
        created_by=user.account_id or user.user_id,
    )
    audit(session, request, user, "panel.share", user.tenant_id, panel_id)
    session.commit()
    return describe_sharing(session, panel, version_id)


@router.get("/panels/{panel_id}/versions")
def list_panel_versions(
    panel_id: str,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return PanelService(session).list_versions(panel_id)


@router.post("/panels/{panel_id}/versions/{version_id}/restore")
def restore_panel_version(
    panel_id: str,
    version_id: str,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:write"])),
) -> dict[str, Any]:
    return PanelService(session).restore_version(panel_id, version_id)


@router.get("/internal/panels/{panel_id}/render", response_class=HTMLResponse)
def render_panel_host(panel_id: str, request: Request, session: SessionDep):
    """Only the isolated panel host may render by ID without a browser session."""
    from sqlalchemy import select

    from wotbot.auth.actor import OPERATOR, actor_scope
    from wotbot.core.api_dependencies import require_internal_credential
    from wotbot.panels.models import Panel
    from wotbot.tenants.context import tenant_scope
    from wotbot.tenants.models import Tenant

    require_internal_credential(request)
    with all_tenants_scope():
        tenant_id = session.scalar(
            select(Panel.tenant_id)
            .join(Tenant, Tenant.id == Panel.tenant_id)
            .where(
                Panel.id == panel_id,
                Tenant.status == "active",
                Tenant.features["panels"].as_boolean().is_not(False),
            )
        )
    if not tenant_id:
        raise HTTPException(404, "Panel not found")
    with tenant_scope(tenant_id), actor_scope(OPERATOR):
        html, title, contents = PanelService(session).get_render_payload(panel_id)
    return HTMLResponse(content=wrap_panel_document(html, title, data=contents))


@router.get("/panels/{panel_id}/render", response_class=HTMLResponse)
def render_panel(
    panel_id: str,
    session: SessionDep,
    user: User = Depends(require_scopes(["things:read"])),
) -> HTMLResponse:
    html, title, contents = PanelService(session).get_render_payload(panel_id)
    return HTMLResponse(content=wrap_panel_document(html, title, data=contents))


@router.patch("/panels/{panel_id}")
def update_panel(
    panel_id: str,
    session: SessionDep,
    body: UpdatePanelBody = Body(...),
    _user: User = Depends(require_scopes(["things:write"])),
) -> dict[str, Any]:
    return PanelService(session).update_panel(
        panel_id,
        title=body.title,
        html=body.html,
        capabilities=body.capabilities,
        data=body.data,
    )


@router.delete("/panels/{panel_id}")
def delete_panel(
    panel_id: str,
    session: SessionDep,
    _user: User = Depends(require_scopes(["things:write"])),
) -> dict[str, str]:
    PanelService(session).delete_panel(panel_id)
    return {"status": "deleted"}
