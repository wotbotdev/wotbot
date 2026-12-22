"""View links: what a token shows and what it may do, on Postgres."""

from __future__ import annotations

import os
import unittest
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.tenant_helpers import reset_tenants
from wotbot.agent_api.artifacts import ArtifactStore
from wotbot.agent_api.downloads import ArtifactDownloadLinks
from wotbot.api.wot_runtime import router as runtime_router
from wotbot.api_keys.models import ApiKey
from wotbot.api_keys.store import create_api_key
from wotbot.auth.actor import Actor, actor_scope
from wotbot.catalog.router import router as catalog_router
from wotbot.catalog.sharing import Share, replace_shares
from wotbot.catalog.store import create_thing
from wotbot.clients.wot_runtime import WotRuntimeClient
from wotbot.core.config import get_settings
from wotbot.core.database import (
    get_connection_pool,
    get_session_factory,
    get_sqlalchemy_engine,
    init_db,
)
from wotbot.core.scopes import ROLE_SCOPES
from wotbot.core.time import utc_now
from wotbot.panels.models import Panel, PanelVersion
from wotbot.panels.service import PanelService
from wotbot.tenants import tenant_scope
from wotbot.tenants.store import create_tenant
from wotbot.users.store import create_user
from wotbot.views.router import router as views_router
from wotbot.views.service import resolve_view, view_url
from wotbot.views.tokens import issue_view_token, read_view_token

pytestmark = pytest.mark.skipif(
    not os.getenv("WOTBOT_TEST_DATABASE_URL"),
    reason="WOTBOT_TEST_DATABASE_URL is required for Postgres view tests",
)

LAMP, HEATER, SAFE = "urn:alpha:lamp", "urn:alpha:heater", "urn:alpha:safe"
_OK = {"ok": True, "result": {"payload": {"kind": "inline", "data": 1}}}
FIGURE = {"data": [{"type": "scatter", "x": [1, 2], "y": [3, 4]}], "layout": {"title": "</script>"}}


def _close_cached_handles() -> None:
    if get_connection_pool.cache_info().currsize:
        get_connection_pool().close()
    get_connection_pool.cache_clear()
    get_session_factory.cache_clear()
    if get_sqlalchemy_engine.cache_info().currsize:
        get_sqlalchemy_engine().dispose()
    get_sqlalchemy_engine.cache_clear()


def _td(thing_id: str) -> dict:
    return {
        "@context": "https://www.w3.org/2022/wot/td/v1.1",
        "id": thing_id,
        "title": thing_id.rsplit(":", 1)[-1],
        "securityDefinitions": {"nosec_sc": {"scheme": "nosec"}},
        "security": "nosec_sc",
    }


class _Settings:
    view_signing_key = "test-view-signing-key"
    internal_api_key = "internal"
    public_ui_origin = "https://ui.example.org"


class TokenTestCase(unittest.TestCase):
    def test_tokens_name_their_key_and_artifact_and_cannot_be_forged(self) -> None:
        token = issue_view_token(_Settings, owner="key-1", artifact_id="art-1")
        self.assertTrue(token.startswith("wbv_"))
        self.assertEqual(read_view_token(_Settings, token), ("key-1", "art-1", None))
        pinned = issue_view_token(_Settings, owner="key-1", artifact_id="art-1", version_id="v2")
        self.assertEqual(read_view_token(_Settings, pinned), ("key-1", "art-1", "v2"))
        payload, signature = token.split(".")
        forged = issue_view_token(_Settings, owner="key-2", artifact_id="art-1")
        for bad in (
            payload + "." + forged.split(".")[1],
            forged.split(".")[0] + "." + signature,
            token[:-2],
            "wbv_",
            "not-a-token",
        ):
            self.assertIsNone(read_view_token(_Settings, bad), bad)

    def test_changing_the_signing_key_revokes_every_link(self) -> None:
        token = issue_view_token(_Settings, owner="key-1", artifact_id="art-1")

        class Rotated(_Settings):
            view_signing_key = "rotated"

        self.assertIsNone(read_view_token(Rotated, token))

    def test_without_any_secret_there_are_no_links(self) -> None:
        class Unset(_Settings):
            view_signing_key = ""
            internal_api_key = ""

        self.assertIsNone(issue_view_token(Unset, owner="k", artifact_id="a"))


class ViewTestCase(unittest.TestCase):
    """Mia's key made a panel that shows the lamp and switches the heater, a chart
    and a picture. The lamp is shared with everyone to view, the heater with Mia
    to use, the safe with nobody."""

    def setUp(self) -> None:
        names = ("REGISTRY_DATABASE_URL", "VIEW_SIGNING_KEY", "PUBLIC_UI_ORIGIN")
        self._saved_env = {name: os.environ.get(name) for name in names}
        os.environ["REGISTRY_DATABASE_URL"] = os.environ["WOTBOT_TEST_DATABASE_URL"]
        os.environ["VIEW_SIGNING_KEY"] = "test-view-signing-key"
        os.environ["PUBLIC_UI_ORIGIN"] = "https://ui.example.org"
        get_settings.cache_clear()
        _close_cached_handles()
        init_db()
        with get_connection_pool().connection() as connection:
            reset_tenants(connection)
            connection.commit()
        self.sessions = get_session_factory()
        self.settings = get_settings()
        with self.sessions() as session:
            create_tenant(session, tenant_id="alpha", title="Alpha")
            session.commit()
        with tenant_scope("alpha"), self.sessions() as session:
            ada = create_user(session, email="ada@example.org", role="admin").id
            self.mia = create_user(session, email="mia@example.org", role="member").id
            for thing_id in (LAMP, HEATER, SAFE):
                create_thing(session, _td(thing_id))
            replace_shares(session, LAMP, [Share(None, "view")], created_by=ada)
            replace_shares(session, HEATER, [Share(self.mia, "use")], created_by=ada)
            session.commit()
        self.key = self._key(["agent:invoke", "things:read", "things:operate"])
        self.store = ArtifactStore(self.sessions)
        self.panel_id = self._panel(
            [
                {"thingId": LAMP, "ops": ["readProperty", "observeProperty"]},
                {"thingId": HEATER, "ops": ["readProperty", "invokeAction"]},
            ]
        )
        self._put(
            "panel-art", self._panel_metadata(self.panel_id), "application/vnd.wotbot.panel+json"
        )
        self._put(
            "chart-art",
            {
                "kind": "plotly",
                "resultKind": "wotbot.plotly",
                "figure": FIGURE,
                "previewPng": "AAAA",
            },
            "application/vnd.plotly.v1+json",
            executor_artifact_id="chart.json",
        )
        self._put("png-art", {"kind": "image"}, "image/png", executor_artifact_id="plot.png")
        self._put("svg-art", {"kind": "image"}, "image/svg+xml", executor_artifact_id="plot.svg")
        app = FastAPI()
        app.include_router(views_router)
        app.include_router(runtime_router)
        app.include_router(catalog_router)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        with get_connection_pool().connection() as connection:
            connection.execute("TRUNCATE a2a_artifacts, api_keys, panels CASCADE")
            reset_tenants(connection)
            connection.commit()
        _close_cached_handles()
        for name, value in self._saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        get_settings.cache_clear()

    def _key(self, scopes: list[str]) -> str:
        with self.sessions() as session:
            record, _ = create_api_key(
                session,
                user_id=self.mia,
                name="views",
                scopes=scopes,
                tenant_id="alpha",
                owner_user_id=self.mia,
            )
        return str(record.id)

    def _panel(self, capabilities: list[dict]) -> str:
        actor = Actor(
            scopes=frozenset(ROLE_SCOPES["member"]), user_id=self.mia, api_key_id=self.key
        )
        with tenant_scope("alpha"), actor_scope(actor), self.sessions() as session:
            panel = PanelService(session).create_panel(
                title="Heating",
                html="<p>heating</p>",
                capabilities=capabilities,
                source_thread_id=None,
            )
            session.commit()
            return panel["id"]

    def _panel_metadata(self, panel_id: str) -> dict:
        with tenant_scope("alpha"), self.sessions() as session:
            version = session.scalar(
                select(PanelVersion.id).where(PanelVersion.panel_id == panel_id)
            )
        return {
            "panelVersionId": version,
            "descriptor": {
                "kind": "wotbot.panel",
                "panelId": panel_id,
                "panelUrl": f"https://ui.example.org/panels?panelId={panel_id}",
            },
        }

    def _put(self, artifact_id, metadata, media_type, *, executor_artifact_id=None, owner=None):
        self.store._put(
            artifact_id,
            "task-1",
            owner or self.key,
            artifact_id,
            media_type,
            metadata,
            executor_artifact_id,
        )

    def _token(self, artifact_id: str, owner: str | None = None) -> str:
        return issue_view_token(self.settings, owner=owner or self.key, artifact_id=artifact_id)

    def _auth(self, artifact_id: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token(artifact_id)}"}

    def test_a_panel_view_acts_for_the_key_limited_to_the_panel(self) -> None:
        view = resolve_view(self._token("panel-art"), session_factory=self.sessions)
        self.assertEqual(view.kind, "panel")
        self.assertEqual(view.panel_id, self.panel_id)
        self.assertEqual(view.principal.things, frozenset({LAMP, HEATER}))
        self.assertEqual(sorted(view.principal.scopes), ["things:operate", "things:read"])
        self.assertEqual(view.principal.auth_type, "view")

    def _edit_panel(self, **changes) -> str:
        """Save another version of the panel and return its ID."""
        actor = Actor(
            scopes=frozenset(ROLE_SCOPES["member"]), user_id=self.mia, api_key_id=self.key
        )
        with tenant_scope("alpha"), actor_scope(actor), self.sessions() as session:
            service = PanelService(session)
            service.update_panel(self.panel_id, **changes)
            version = service.latest_version_id(self.panel_id)
            session.commit()
        return version

    def test_a_link_keeps_showing_the_version_it_was_made_for(self) -> None:
        latest = self._edit_panel(
            title="Safe",
            html="<p>edited</p>",
            capabilities=[{"thingId": LAMP, "ops": ["readProperty"]}],
        )

        def show(version_id=None):
            record = self.store._get("panel-art", self.key)
            url = view_url(self.settings, record, version_id=version_id)
            return resolve_view(url.split("/v/")[1], session_factory=self.sessions, document=True)

        made_for = show()
        self.assertEqual(
            (made_for.title, made_for.render_payload[0]), ("Heating", "<p>heating</p>")
        )
        # Its controls match its own markup, not the edited panel's.
        self.assertEqual(made_for.principal.things, frozenset({LAMP, HEATER}))
        edited = show(latest)
        self.assertEqual((edited.title, edited.render_payload[0]), ("Safe", "<p>edited</p>"))
        self.assertEqual(edited.principal.things, frozenset({LAMP}))
        self.assertEqual(edited.principal.scopes, ["things:read"])

    def test_a_link_cannot_name_a_version_of_another_panel(self) -> None:
        other = self._panel_metadata(self._panel([]))["panelVersionId"]
        for version in (other, "missing"):
            token = issue_view_token(
                self.settings, owner=self.key, artifact_id="panel-art", version_id=version
            )
            self.assertIsNone(resolve_view(token, session_factory=self.sessions))

    def test_a_read_only_panel_gets_no_operate_rights(self) -> None:
        panel = self._panel([{"thingId": LAMP, "ops": ["readProperty"]}])
        self._put("reader-art", self._panel_metadata(panel), "application/vnd.wotbot.panel+json")
        view = resolve_view(self._token("reader-art"), session_factory=self.sessions)
        self.assertEqual(view.principal.scopes, ["things:read"])
        # Mia may use the heater, but this panel does not show it.
        auth = {"Authorization": f"Bearer {self._token('reader-art')}"}
        with patch.object(WotRuntimeClient, "_request", AsyncMock(return_value=_OK)):
            heater = self.client.post(
                "/api/wot/runtime/read-property",
                headers=auth,
                json={"thing_id": HEATER, "property_name": "on"},
            )
            lamp = self.client.post(
                "/api/wot/runtime/read-property",
                headers=auth,
                json={"thing_id": LAMP, "property_name": "on"},
            )
        self.assertEqual((heater.status_code, lamp.status_code), (404, 200))

    def test_a_key_without_operate_rights_shows_no_controls(self) -> None:
        reader = self._key(["agent:invoke", "things:read"])
        self._put(
            "panel-of-reader",
            self._panel_metadata(self.panel_id),
            "application/vnd.wotbot.panel+json",
            owner=reader,
        )
        view = resolve_view(self._token("panel-of-reader", reader), session_factory=self.sessions)
        # The panel's owner is the other key, but Mia made both and may see it.
        self.assertIsNotNone(view)
        self.assertNotIn("things:operate", view.principal.scopes)
        ops = {op for entry in view.capabilities for op in entry["ops"]}
        self.assertNotIn("invokeAction", ops)

    def test_charts_and_pictures_have_no_device_access(self) -> None:
        for artifact_id, kind in (("chart-art", "plotly"), ("png-art", "image")):
            view = resolve_view(self._token(artifact_id), session_factory=self.sessions)
            self.assertEqual(view.kind, kind)
            self.assertEqual(view.principal.scopes, [])
            self.assertEqual(view.principal.things, frozenset())
        self.assertIsNone(resolve_view(self._token("svg-art"), session_factory=self.sessions))

    def test_views_end_with_the_key_the_artifact_or_the_panel(self) -> None:
        token = self._token("panel-art")
        self.assertIsNotNone(resolve_view(token, session_factory=self.sessions))
        self.assertIsNone(resolve_view(self._token("missing"), session_factory=self.sessions))
        other = self._key(["agent:invoke", "things:read"])
        # A token for another key does not reach this key's artifact.
        self.assertIsNone(
            resolve_view(self._token("panel-art", other), session_factory=self.sessions)
        )
        with tenant_scope("alpha"), self.sessions() as session:
            session.delete(session.get(Panel, self.panel_id))
            session.commit()
        self.assertIsNone(resolve_view(token, session_factory=self.sessions))
        chart = self._token("chart-art")
        with self.sessions() as session:
            session.get(ApiKey, self.key).is_active = False
            session.commit()
        self.assertIsNone(resolve_view(chart, session_factory=self.sessions))

    def test_expired_artifacts_have_no_view(self) -> None:
        self._put(
            "old-art",
            {"kind": "image", "expiresAt": (utc_now() - timedelta(minutes=1)).isoformat()},
            "image/png",
            executor_artifact_id="old.png",
        )
        self.assertIsNone(resolve_view(self._token("old-art"), session_factory=self.sessions))
        import asyncio

        from a2a.types import Artifact

        from wotbot.a2a.downloads import ArtifactDownloadLinks as A2ALinks

        record = self.store._get("old-art", self.key)
        artifact = Artifact(artifact_id=record.id)
        asyncio.run(
            A2ALinks(self.settings, artifact_store=self.store)._present_artifact(artifact, record)
        )
        self.assertNotIn("viewUrl", artifact.metadata)

    def test_the_view_describes_itself(self) -> None:
        response = self.client.get("/api/views/current", headers=self._auth("panel-art"))
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["kind"], "panel")
        self.assertEqual(body["title"], "Heating")
        self.assertEqual(body["panel"]["id"], self.panel_id)
        self.assertTrue(body["panel"]["canOperate"])
        chart = self.client.get("/api/views/current", headers=self._auth("chart-art")).json()
        self.assertEqual(chart["kind"], "plotly")
        self.assertEqual(chart["title"], "</script>")  # the figure's own title
        self.assertNotIn("figure", chart)
        self.assertEqual(
            self.client.get(
                "/api/views/current", headers={"Authorization": "Bearer wbv_x.y"}
            ).status_code,
            401,
        )

    def test_a_chart_view_is_a_standalone_document(self) -> None:
        response = self.client.get("/api/views/document", headers=self._auth("chart-art"))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("Plotly.newPlot", response.text)
        # The figure cannot end the script element early.
        self.assertNotIn('</script>"', response.text)
        # The page is named after the chart, not after its export file.
        self.assertIn('document.title = "<\\/script>"', response.text)

    def test_panel_document_rechecks_the_key(self):
        path = "/api/views/document"
        auth = self._auth("panel-art")
        response = self.client.get(path, headers=auth)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("<p>heating</p>", response.text)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertEqual(self.client.get(path).status_code, 401)
        with self.sessions() as session:
            session.get(ApiKey, self.key).is_active = False
            session.commit()
        self.assertEqual(self.client.get(path, headers=auth).status_code, 401)

    def test_disabling_panels_invalidates_existing_panel_views_only(self):
        from wotbot.tenants.store import update_tenant

        with self.sessions() as session:
            update_tenant(session, "alpha", features={"panels": False})
            session.commit()
        auth = self._auth("panel-art")
        for path in ("current", "document"):
            self.assertEqual(self.client.get("/api/views/" + path, headers=auth).status_code, 401)
        response = self.client.post(
            "/api/wot/runtime/read-property",
            headers=auth,
            json={"thing_id": LAMP, "property_name": "on"},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            self.client.get("/api/views/current", headers=self._auth("chart-art")).status_code, 200
        )

    def test_each_call_needs_one_matching_capability(self):
        panel = self._panel(
            [
                {
                    "thingId": HEATER,
                    "ops": ["readProperty", "observeProperty"],
                    "affordances": ["on"],
                },
                {"thingId": HEATER, "ops": ["invokeAction"], "affordances": ["toggle"]},
                {"thingId": HEATER, "ops": ["subscribeEvent"], "affordances": ["overheat"]},
                {"thingId": LAMP, "ops": ["writeProperty"], "affordances": ["on"]},
            ]
        )
        self._put("restricted", self._panel_metadata(panel), "application/vnd.wotbot.panel+json")
        auth = self._auth("restricted")
        with patch.object(WotRuntimeClient, "_request", AsyncMock(return_value=_OK)) as runtime:
            for path, field, name in [
                ("write-property", "property_name", "on"),
                ("invoke-action", "action_name", "on"),
                ("read-property", "property_name", "toggle"),
                ("observe-property", "property_name", "other"),
                ("subscribe-event", "event_name", "toggle"),
            ]:
                response = self.client.post(
                    "/api/wot/runtime/" + path, headers=auth, json={"thing_id": HEATER, field: name}
                )
                self.assertEqual(response.status_code, 403, (path, response.text))
            runtime.assert_not_called()
            for path, field, name in [
                ("invoke-action", "action_name", "toggle"),
                ("subscribe-event", "event_name", "overheat"),
            ]:
                response = self.client.post(
                    "/api/wot/runtime/" + path, headers=auth, json={"thing_id": HEATER, field: name}
                )
                self.assertEqual(response.status_code, 200, response.text)

    def test_manager_visibility_survives_scope_reduction_only_for_declared_things(self):
        with tenant_scope("alpha"), self.sessions() as session:
            admin = create_user(session, email="manager@example.org", role="admin").id
            session.commit()
        with self.sessions() as session:
            key, _ = create_api_key(
                session,
                user_id=admin,
                name="manager",
                tenant_id="alpha",
                owner_user_id=admin,
                scopes=["agent:invoke", "things:read", "things:write"],
            )
            owner = key.id
        panel = self._panel([{"thingId": SAFE, "ops": ["readProperty"]}])
        self._put(
            "managed", self._panel_metadata(panel), "application/vnd.wotbot.panel+json", owner=owner
        )
        auth = {"Authorization": f"Bearer {self._token('managed', owner)}"}
        with patch.object(WotRuntimeClient, "_request", AsyncMock(return_value=_OK)):
            for thing, status in ((SAFE, 200), (HEATER, 404)):
                response = self.client.post(
                    "/api/wot/runtime/read-property",
                    headers=auth,
                    json={"thing_id": thing, "property_name": "on"},
                )
                self.assertEqual(response.status_code, status, response.text)

    def test_view_handles_are_private_to_each_frame_and_separate_from_the_key(self):
        auth = self._auth("panel-art")

        def observe(consumer):
            with patch.object(WotRuntimeClient, "_request", AsyncMock(return_value=_OK)) as runtime:
                response = self.client.post(
                    "/api/wot/runtime/observe-property",
                    headers=auth,
                    params={"view_session": consumer},
                    json={"thing_id": LAMP, "property_name": "on"},
                )
                self.assertEqual(response.status_code, 200, response.text)
                return runtime.await_args.args[2]["subscription_namespace"]

        first, second = observe("first"), observe("second")
        self.assertNotEqual(first, second)
        self.assertEqual(first, observe("first"))
        for foreign in (second, f"key:alpha:{self.key}"):
            status = {"exists": True, "namespace": foreign, "thingId": LAMP}
            with (
                patch.object(
                    WotRuntimeClient, "subscription_status", AsyncMock(return_value=status)
                ),
                patch.object(WotRuntimeClient, "_request", AsyncMock()) as runtime,
            ):
                for op, field in (("remove", "removed"), ("renew", "renewed")):
                    response = self.client.post(
                        f"/api/wot/runtime/{op}-subscription?view_session=first",
                        headers=auth,
                        json={"subscription_id": "external"},
                    )
                    self.assertEqual(response.json(), {field: False})
                runtime.assert_not_called()

    def test_view_tokens_work_nowhere_else(self) -> None:
        response = self.client.get("/api/things", headers=self._auth("panel-art"))
        self.assertEqual(response.status_code, 401)

    def test_panel_views_reach_only_the_panels_things(self) -> None:
        auth = self._auth("panel-art")
        read = {"property_name": "on"}
        with patch.object(WotRuntimeClient, "_request", AsyncMock(return_value=_OK)):
            post = self.client.post
            calls = {
                "read the lamp": post(
                    "/api/wot/runtime/read-property", headers=auth, json={"thing_id": LAMP, **read}
                ),
                "switch the heater": post(
                    "/api/wot/runtime/invoke-action",
                    headers=auth,
                    json={"thing_id": HEATER, "action_name": "toggle"},
                ),
                # Mia may not use the lamp: shared with everyone to view only.
                "switch the lamp": post(
                    "/api/wot/runtime/invoke-action",
                    headers=auth,
                    json={"thing_id": LAMP, "action_name": "toggle"},
                ),
                # The safe is not shared with Mia, and not on the panel either.
                "read the safe": post(
                    "/api/wot/runtime/read-property", headers=auth, json={"thing_id": SAFE, **read}
                ),
            }
        self.assertEqual(
            {name: response.status_code for name, response in calls.items()},
            {
                "read the lamp": 200,
                "switch the heater": 200,
                "switch the lamp": 403,
                "read the safe": 404,
            },
        )

    def test_a_chart_view_cannot_reach_devices(self) -> None:
        with patch.object(WotRuntimeClient, "_request", AsyncMock(return_value=_OK)):
            response = self.client.post(
                "/api/wot/runtime/read-property",
                headers=self._auth("chart-art"),
                json={"thing_id": LAMP, "property_name": "on"},
            )
        self.assertEqual(response.status_code, 403)

    def test_descriptors_carry_the_view_link_but_not_the_picture(self) -> None:
        import asyncio

        links = ArtifactDownloadLinks(self.settings, artifact_store=self.store)
        for artifact_id in ("panel-art", "chart-art", "png-art"):
            record = self.store._get(artifact_id, self.key)
            descriptor = asyncio.run(links.descriptor(self.key, record))
            self.assertEqual(
                descriptor["viewUrl"], "https://ui.example.org/v/" + self._token(artifact_id)
            )
            self.assertNotIn("previewPng", descriptor)
        self.assertIsNone(view_url(self.settings, self.store._get("svg-art", self.key)))
