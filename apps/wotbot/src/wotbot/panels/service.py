from __future__ import annotations

import uuid
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select, true
from sqlalchemy.orm import Session

from wotbot.auth.actor import current_actor
from wotbot.core.time import utc_now
from wotbot.panels.access import (
    limit_ops,
    ops_at,
    owned_by,
    owner_of_new_panel,
    panel_level,
    panel_levels,
    sees_every_panel,
    visible_to,
)
from wotbot.panels.data import data_contents, load_data, prune_data, validate_data_refs
from wotbot.panels.models import Panel, PanelVersion

VersionSource = str
VERSION_SOURCES = {"initial", "manual", "ai", "restore"}
ALLOWED_CAPABILITY_OPS = {
    "readProperty",
    "writeProperty",
    "invokeAction",
    "observeProperty",
    "subscribeEvent",
}


_COPY_NOTE = (
    "This panel is shared with the user, who cannot change it. To change a copy, call "
    "create_web_interface without panel_id and base_version_id: it becomes the user's own "
    "panel, which reaches only Things they have access to themselves."
)


def _serialize(
    panel: Panel, *, include_html: bool = False, access: str = "manage"
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": panel.id,
        "title": panel.title,
        # manage, or use or view for whom it is shared with
        "access": access,
        "capabilities": limit_ops(panel.capabilities or [], ops_at(access)),
        "data": panel.data or {},
        "source_thread_id": panel.source_thread_id if access == "manage" else None,
        "created_at": panel.created_at.isoformat() if panel.created_at else None,
        "updated_at": panel.updated_at.isoformat() if panel.updated_at else None,
    }
    if include_html:
        data["html"] = panel.html
    return data


def _serialize_version(
    version: PanelVersion,
    *,
    include_html: bool = False,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": version.id,
        "panel_id": version.panel_id,
        "version": version.version_number,
        "source": version.source,
        "title": version.title,
        "capabilities": version.capabilities,
        "data": version.data or {},
        "created_at": version.created_at.isoformat() if version.created_at else None,
    }
    if include_html:
        data["html"] = version.html
    return data


class PanelService:
    """Panels the current actor may open (see panels/access.py); others answer 404.

    Only their owner and admins may change them or see older versions.
    """

    def __init__(self, session: Session):
        self._session = session

    def list_panels(self, *, summary: bool = False) -> dict[str, Any]:
        actor = current_actor()
        statement = (
            select(
                Panel.id,
                Panel.title,
                Panel.updated_at,
                (true() if sees_every_panel(actor) else owned_by(actor)).label("manages"),
            ).order_by(Panel.updated_at.desc(), Panel.id)
            if summary
            else select(Panel).order_by(Panel.created_at.desc())
        )
        if not sees_every_panel(actor):
            statement = statement.where(visible_to(actor))
        if summary:
            return {"items": [dict(row) for row in self._session.execute(statement).mappings()]}
        panels = self._session.scalars(statement).all()
        levels = panel_levels(self._session, panels, actor)
        return {"items": [_serialize(panel, access=levels[panel.id] or "view") for panel in panels]}

    def create_panel(
        self,
        *,
        title: str,
        html: str,
        capabilities: list[dict[str, Any]],
        source_thread_id: str | None,
        data: dict[str, str] | None = None,
        commit: bool = True,
    ) -> dict[str, Any]:
        if not isinstance(html, str) or not html.strip():
            raise HTTPException(status_code=422, detail="html must not be empty")
        panel = Panel(
            id=uuid.uuid4().hex,
            title=title or "Untitled panel",
            html=html,
            capabilities=_clean_capabilities(capabilities),
            data=self._retain_data(data),
            source_thread_id=source_thread_id,
        )
        panel.owner_user_id, panel.owner_api_key_id = owner_of_new_panel(current_actor())
        self._session.add(panel)
        self._session.flush()
        self._append_version(panel, source="initial")
        return self._finish(panel, commit)

    def _finish(self, panel: Panel, commit: bool) -> dict[str, Any]:
        self._session.flush()
        result = _serialize(panel)
        if commit:
            self._session.commit()
        return result

    def latest_version_id(self, panel_id: str) -> str | None:
        return self._session.scalar(
            select(PanelVersion.id)
            .where(PanelVersion.panel_id == panel_id)
            .order_by(PanelVersion.version_number.desc())
            .limit(1)
        )

    def for_edit(self, panel_id: str) -> dict[str, Any]:
        # Read the definition and its base under one short lock, released before validation.
        panel = self._get_or_404(panel_id, lock=True)
        editable = panel_level(self._session, panel, current_actor()) == "manage"
        return {
            "panel_id": panel.id,
            "base_version_id": self.latest_version_id(panel.id) if editable else None,
            **({} if editable else {"note": _COPY_NOTE}),
            "title": panel.title,
            "html": panel.html,
            "data": panel.data or {},
            "capabilities": [
                {
                    "thing_id": cap["thingId"],
                    "ops": cap["ops"],
                    "affordances": cap.get("affordances", []),
                }
                for cap in panel.capabilities
            ],
        }

    def get_panel(self, panel_id: str, *, include_html: bool = False) -> dict[str, Any]:
        panel = self._get_or_404(panel_id)
        access = panel_level(self._session, panel, current_actor()) or "view"
        return _serialize(panel, include_html=include_html, access=access)

    def get_render_payload(self, panel_id: str) -> tuple[str, str, dict[str, str]]:
        """Read markup and its attachment references from the same panel revision."""
        panel = self._get_or_404(panel_id)
        from wotbot.tenants.policy import load_policy

        load_policy(panel.tenant_id).require("panels")
        try:
            return panel.html, panel.title, data_contents(self._session, panel.data)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def _retain_data(self, data: dict[str, str] | None) -> dict[str, str]:
        try:
            refs = validate_data_refs(data)
            load_data(self._session, refs, retain=True)
            return refs
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def update_panel(
        self,
        panel_id: str,
        *,
        title: str | None = None,
        html: str | None = None,
        capabilities: list[dict[str, Any]] | None = None,
        data: dict[str, str] | None = None,
        version_source: VersionSource = "manual",
        base_version_id: str | None = None,
        commit: bool = True,
    ) -> dict[str, Any]:
        panel = self.for_change(panel_id)
        if base_version_id is not None and base_version_id != self.latest_version_id(panel_id):
            raise HTTPException(409, "Panel changed. Read it again before editing.")
        next_title = panel.title
        next_html = panel.html
        next_capabilities = panel.capabilities or []
        next_data = panel.data or {}

        if title is not None and title.strip():
            next_title = title.strip()
        if html is not None:
            if not html.strip():
                raise HTTPException(status_code=422, detail="html must not be empty")
            next_html = html
        if capabilities is not None:
            next_capabilities = _clean_capabilities(capabilities)
        if data is not None:
            next_data = self._retain_data(data)

        if (
            next_title == panel.title
            and next_html == panel.html
            and next_capabilities == (panel.capabilities or [])
            and next_data == (panel.data or {})
        ):
            return _serialize(panel)

        self._ensure_initial_version(panel)
        panel.title = next_title
        panel.html = next_html
        panel.capabilities = next_capabilities
        panel.data = next_data
        panel.updated_at = utc_now()
        self._append_version(panel, source=version_source)
        return self._finish(panel, commit)

    def list_versions(self, panel_id: str) -> dict[str, Any]:
        self.for_change(panel_id, lock=False)
        versions = self._session.scalars(
            select(PanelVersion)
            .where(PanelVersion.panel_id == panel_id)
            .order_by(PanelVersion.version_number.desc())
        ).all()
        return {"items": [_serialize_version(version) for version in versions]}

    def restore_version(self, panel_id: str, version_id: str) -> dict[str, Any]:
        panel = self.for_change(panel_id)
        version = self._session.get(PanelVersion, version_id)
        if version is None or version.panel_id != panel.id:
            raise HTTPException(status_code=404, detail="Panel version not found")

        if (
            panel.title == version.title
            and panel.html == version.html
            and (panel.capabilities or []) == (version.capabilities or [])
            and (panel.data or {}) == (version.data or {})
        ):
            return _serialize(panel)

        panel.title = version.title
        panel.html = version.html
        panel.capabilities = version.capabilities or []
        panel.data = self._retain_data(version.data)
        panel.updated_at = utc_now()
        self._append_version(panel, source="restore")
        self._session.commit()
        self._session.refresh(panel)
        return _serialize(panel)

    def delete_panel(self, panel_id: str) -> None:
        panel = self.for_change(panel_id)
        candidates = set((panel.data or {}).values())
        for data in self._session.scalars(
            select(PanelVersion.data).where(PanelVersion.panel_id == panel_id)
        ):
            candidates.update((data or {}).values())
        self._session.delete(panel)
        self._session.flush()
        if candidates:
            prune_data(self._session, candidates)
        self._session.commit()

    def _get_or_404(self, panel_id: str, *, lock: bool = False) -> Panel:
        panel = self._session.get(Panel, panel_id, with_for_update=lock, populate_existing=lock)
        if panel is None or panel_level(self._session, panel, current_actor()) is None:
            raise HTTPException(status_code=404, detail="Panel not found")
        return panel

    def for_change(self, panel_id: str, *, lock: bool = True) -> Panel:
        """A panel the actor may change and share, not just one shared with them."""
        panel = self._get_or_404(panel_id, lock=lock)
        if panel_level(self._session, panel, current_actor()) != "manage":
            raise HTTPException(
                403, "This panel is shared with you. Only its owner and admins can change it."
            )
        return panel

    def _ensure_initial_version(self, panel: Panel) -> None:
        existing_id = self._session.scalar(
            select(PanelVersion.id).where(PanelVersion.panel_id == panel.id).limit(1)
        )
        if existing_id is None:
            self._append_version(panel, source="initial")

    def _append_version(self, panel: Panel, *, source: VersionSource) -> PanelVersion:
        current_max = self._session.scalar(
            select(func.coalesce(func.max(PanelVersion.version_number), 0)).where(
                PanelVersion.panel_id == panel.id
            )
        )
        version = PanelVersion(
            id=uuid.uuid4().hex,
            panel_id=panel.id,
            version_number=(current_max or 0) + 1,
            source=_clean_version_source(source),
            title=panel.title,
            html=panel.html,
            capabilities=panel.capabilities or [],
            data=panel.data or {},
        )
        self._session.add(version)
        return version


def _clean_capabilities(capabilities: Any) -> list[dict[str, Any]]:
    if not isinstance(capabilities, list):
        return []
    cleaned: list[dict[str, Any]] = []
    for entry in capabilities:
        if not isinstance(entry, dict):
            continue
        thing_id = entry.get("thingId")
        ops = entry.get("ops")
        if not isinstance(thing_id, str) or not thing_id or not isinstance(ops, list):
            continue
        cleaned_ops = [op for op in ops if isinstance(op, str) and op in ALLOWED_CAPABILITY_OPS]
        if not cleaned_ops:
            continue
        affordances = entry.get("affordances")
        cleaned.append(
            {
                "thingId": thing_id,
                "affordances": [a for a in affordances if isinstance(a, str)]
                if isinstance(affordances, list)
                else [],
                "ops": cleaned_ops,
            }
        )
    return cleaned


def _clean_version_source(source: VersionSource) -> str:
    return source if source in VERSION_SOURCES else "manual"
