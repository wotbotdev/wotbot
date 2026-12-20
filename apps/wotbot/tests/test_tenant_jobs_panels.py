"""Jobs, panels and virtual Things stay inside their tenant, on Postgres."""

from __future__ import annotations

import hashlib
import os
import unittest
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.tenant_helpers import reset_tenants
from wotbot.api_keys.store import create_api_key
from wotbot.core.config import get_settings
from wotbot.core.database import (
    get_connection_pool,
    get_session_factory,
    get_sqlalchemy_engine,
    init_db,
)
from wotbot.core.settings import Settings
from wotbot.core.time import utc_now
from wotbot.jobs.executor import JobExecutor
from wotbot.jobs.schemas import CreateJobRequest
from wotbot.jobs.stores import JobStore
from wotbot.panels.data import resolve_data
from wotbot.panels.reports import save_report
from wotbot.panels.router import router as panels_router
from wotbot.tenants import tenant_scope
from wotbot.tenants.store import create_tenant
from wotbot.virtual_things.builder import VirtualThingBuilder
from wotbot.virtual_things.db import VirtualThing
from wotbot.virtual_things.routes import router as virtual_things_router

pytestmark = pytest.mark.skipif(
    not os.getenv("WOTBOT_TEST_DATABASE_URL"),
    reason="WOTBOT_TEST_DATABASE_URL is required for Postgres tenant tests",
)

_SERVICE_TOKEN = "test-virtual-servient-token"


def _close_cached_handles() -> None:
    if get_connection_pool.cache_info().currsize:
        get_connection_pool().close()
    get_connection_pool.cache_clear()
    get_session_factory.cache_clear()
    if get_sqlalchemy_engine.cache_info().currsize:
        get_sqlalchemy_engine().dispose()
    get_sqlalchemy_engine.cache_clear()


class _Publisher:
    def __init__(self) -> None:
        self.published: list[str] = []

    async def publish_job_run(self, job_id: str, *, run_id: str | None = None) -> None:
        self.published.append(job_id)


class TenantJobsPanelsTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        names = ("REGISTRY_DATABASE_URL", "VIRTUAL_SERVIENT_REGISTRY_TOKEN")
        self._saved_env = {name: os.environ.get(name) for name in names}
        os.environ["REGISTRY_DATABASE_URL"] = os.environ["WOTBOT_TEST_DATABASE_URL"]
        os.environ["VIRTUAL_SERVIENT_REGISTRY_TOKEN"] = _SERVICE_TOKEN
        get_settings.cache_clear()
        _close_cached_handles()
        init_db()
        with get_connection_pool().connection() as connection:
            reset_tenants(connection)
            connection.commit()
        self.sessions = get_session_factory()
        with self.sessions() as session:
            for tenant_id in ("alpha", "beta"):
                create_tenant(session, tenant_id=tenant_id, title=tenant_id.title())
            session.commit()
        app = FastAPI()
        app.include_router(panels_router)
        app.include_router(virtual_things_router)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        # Leave no rows outside the default tenant: migration tests downgrade.
        with get_connection_pool().connection() as connection:
            connection.execute(
                "TRUNCATE api_keys, users, threads, jobs, panels, panel_data, "
                "virtual_things CASCADE"
            )
            connection.commit()
        _close_cached_handles()
        for name, value in self._saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        get_settings.cache_clear()

    def _key(self, tenant_id: str) -> dict[str, str]:
        with self.sessions() as session:
            _, raw = create_api_key(
                session,
                user_id="admin",
                name=tenant_id,
                scopes=["things:read", "things:write"],
                tenant_id=tenant_id,
            )
        return {"Authorization": f"Bearer {raw}"}

    async def test_jobs_run_in_their_own_tenant(self) -> None:
        store = JobStore()
        request = CreateJobRequest(
            name="Lamp report",
            action={"kind": "prompt", "prompt": "Report on the lamp"},
            trigger={"kind": "time", "schedule": {"kind": "interval", "interval_seconds": 60}},
        )
        with tenant_scope("alpha"):
            job = await store.create_job(request, next_run_at=None, subscription_id=None)

        with tenant_scope("beta"):
            self.assertEqual(await store.list_jobs(None), [])
            with self.assertRaises(KeyError):
                await store.get_job(job.id)

        # The worker starts without a tenant; the run happens in the job's.
        agent_runner = AsyncMock()
        agent_runner.run.return_value = {"ok": True, "assistant": "All lamps fine"}
        publisher = _Publisher()
        executor = JobExecutor(
            Settings(), repo=store, agent_runner=agent_runner, event_publisher=publisher
        )
        result = await executor.run_job(job.id, {"source": "manual"})
        self.assertEqual(result["assistant"], "All lamps fine")
        self.assertEqual(publisher.published, [job.id])

        with tenant_scope("alpha"):
            runs = await store.list_job_runs(job.id)
        self.assertEqual([run.response_text for run in runs], ["All lamps fine"])
        with tenant_scope("beta"):
            self.assertEqual(await store.list_job_runs(job.id), [])

        # The scheduler sees the jobs of every tenant.
        self.assertEqual([found.id for found in await store.list_enabled_time_jobs()], [job.id])

    async def test_feature_restrictions_apply_to_direct_routes(self):
        from wotbot.tenants.store import update_tenant

        alpha = self._key("alpha")
        beta = self._key("beta")
        with self.sessions() as session:
            update_tenant(session, "alpha", features={"panels": False, "virtual_things": False})
            session.commit()
        for path in ("/api/panels", "/api/virtual-things/definitions"):
            self.assertEqual(self.client.get(path, headers=alpha).status_code, 403)
            self.assertEqual(self.client.get(path, headers=beta).status_code, 200)

    async def test_panels_stay_in_their_tenant(self) -> None:
        alpha, beta = self._key("alpha"), self._key("beta")
        created = self.client.post(
            "/api/panels", headers=alpha, json={"title": "Lamp", "html": "<p>lamp</p>"}
        )
        self.assertEqual(created.status_code, 200, created.text)
        panel_id = created.json()["id"]

        listed = self.client.get("/api/panels", headers=alpha).json()
        self.assertIn(panel_id, str(listed))
        self.assertNotIn(panel_id, str(self.client.get("/api/panels", headers=beta).json()))
        for path in (
            f"/api/panels/{panel_id}",
            f"/api/panels/{panel_id}/versions",
            f"/api/panels/{panel_id}/render",
        ):
            with self.subTest(path):
                self.assertEqual(self.client.get(path, headers=beta).status_code, 404)

        # Only the internal panel renderer may render outside the current tenant.
        with self.sessions() as session:
            _, raw = create_api_key(
                session, user_id="ui", name="ui", scopes=["platform:manage"], tenant_id=None
            )
        self.assertEqual(
            self.client.get(
                f"/api/panels/{panel_id}/render", headers={"Authorization": f"Bearer {raw}"}
            ).status_code,
            403,
        )
        from types import SimpleNamespace

        self.client.app.state.settings = SimpleNamespace(
            internal_api_key="internal-only", sign_in_enabled=True
        )
        host_path = f"/api/internal/panels/{panel_id}/render"
        self.assertEqual(
            self.client.get(host_path, headers={"Authorization": f"Bearer {raw}"}).status_code, 401
        )
        host_headers = {"Authorization": "Bearer internal-only"}
        rendered = self.client.get(host_path, headers=host_headers)
        self.assertEqual(rendered.status_code, 200, rendered.text)
        self.assertIn("lamp", rendered.text)
        from wotbot.tenants.store import update_tenant

        with self.sessions() as session:
            update_tenant(session, "alpha", features={"panels": False})
            session.commit()
        self.assertEqual(self.client.get(host_path, headers=host_headers).status_code, 404)
        self.assertEqual(
            self.client.get(
                f"/api/panels/{panel_id}/render", headers={"Authorization": f"Bearer {raw}"}
            ).status_code,
            403,
        )

    async def test_panels_are_private_to_whoever_made_them_and_admins(self) -> None:
        from wotbot.auth.actor import Actor, actor_scope
        from wotbot.panels.service import PanelService
        from datetime import timedelta

        from wotbot.users.store import create_session, create_user

        def signed_in(email: str, role: str) -> tuple[str, dict[str, str]]:
            with tenant_scope("alpha"), self.sessions() as session:
                user = create_user(session, email=email, role=role)
                token, _ = create_session(session, user.id, ttl=timedelta(hours=1))
                session.commit()
                return user.id, {"Authorization": f"Bearer {token}"}

        mia_id, mia = signed_in("mia@example.org", "member")
        _, max_ = signed_in("max@example.org", "member")
        _, ada = signed_in("ada@example.org", "admin")
        # Mia's panel, made in a chat: the agent acts for her.
        member = Actor(scopes=frozenset({"things:read"}), user_id=mia_id)
        with tenant_scope("alpha"), actor_scope(member), self.sessions() as session:
            mine = PanelService(session).create_panel(
                title="Mine", html="<p>mine</p>", capabilities=[], source_thread_id=None
            )["id"]
        # An admin's panel, and one from before panels had owners.
        made = self.client.post("/api/panels", headers=ada, json={"title": "A", "html": "<p>a</p>"})
        self.assertEqual(made.status_code, 200, made.text)
        admins = made.json()["id"]
        with tenant_scope("alpha"), self.sessions() as session:
            session.execute(
                text("UPDATE panels SET owner_user_id = NULL WHERE id = :id"), {"id": admins}
            )
            session.commit()

        def listed(headers):
            return {
                item["id"]
                for item in self.client.get("/api/panels", headers=headers).json()["items"]
            }

        self.assertEqual(listed(mia), {mine})
        self.assertEqual(listed(max_), set())
        self.assertEqual(listed(ada), {mine, admins})
        for path in (
            f"/api/panels/{mine}",
            f"/api/panels/{mine}/versions",
            f"/api/panels/{mine}/render",
        ):
            with self.subTest(path):
                self.assertEqual(self.client.get(path, headers=mia).status_code, 200)
                self.assertEqual(self.client.get(path, headers=max_).status_code, 404)
        self.assertEqual(self.client.get(f"/api/panels/{admins}", headers=mia).status_code, 404)

    async def test_expired_panel_evidence_goes_whichever_tenant_saves_next(self) -> None:
        client = AsyncMock()
        client.artifact_metadata.return_value = {
            "filename": "areas.json",
            "mime_type": "application/json",
            "size_bytes": 2,
            "sha256": hashlib.sha256(b"[]").hexdigest(),
            "expires_at": (utc_now() + timedelta(hours=1)).isoformat(),
        }
        client.read_artifact.return_value = b"[]"

        async def save(tenant_id: str) -> None:
            with tenant_scope(tenant_id):
                await save_report(
                    title="Map", document="", thread_id=None, report={}, screenshot_base64=None
                )
                await resolve_data({"areas": "file-areas.json"}, client)

        def stored() -> dict[str, list[str]]:
            with get_connection_pool().connection() as connection:
                return {
                    table: [
                        row["tenant_id"]
                        for row in connection.execute(f"SELECT tenant_id FROM {table}")
                    ]
                    for table in ("panel_validation_reports", "panel_data")
                }

        await save("alpha")
        with get_connection_pool().connection() as connection:
            for table in stored():
                connection.execute(f"UPDATE {table} SET expires_at = now() - interval '1 day'")
            connection.commit()
        await save("beta")
        self.assertEqual(stored(), {"panel_validation_reports": ["beta"], "panel_data": ["beta"]})

    async def test_defining_a_virtual_thing_twice_at_once_is_a_conflict(self) -> None:
        path = "/api/virtual-things/definitions/urn:virtual:lamp"
        body = {"id": "urn:virtual:lamp", "title": "Lamp", "td": {"title": "Lamp"}}
        body |= {"bindings": [], "status": "disabled"}
        alpha = self._key("alpha")
        for _ in range(2):
            self.assertEqual(self.client.put(path, headers=alpha, json=body).status_code, 200)

        taken = "Thing ID 'urn:virtual:lamp' is already in use"
        # Neither request finds the Thing that the other one is about to store.
        get = Session.get

        def unseen(session, model, *args, **kwargs):
            return None if model is VirtualThing else get(session, model, *args, **kwargs)

        with patch.object(Session, "get", unseen):
            response = self.client.put(path, headers=alpha, json=body)
            # The same from the agent's tool.
            with tenant_scope("alpha"):
                answer = VirtualThingBuilder().create(title="Lamp", thing_id="urn:virtual:lamp")
        self.assertEqual((response.status_code, response.json()["detail"]), (409, taken))
        self.assertEqual(answer, {"error": taken})
        unchanged = self.client.get(f"{path}?include_disabled=true", headers=alpha).json()
        self.assertEqual((unchanged["title"], unchanged["version"]), ("Lamp", 2))

    async def test_virtual_things_stay_in_their_tenant(self) -> None:
        with tenant_scope("alpha"), self.sessions() as session:
            session.add(VirtualThing(id="urn:virtual:lamp", title="Lamp", abstract_td={}))
            session.commit()

        def ids(headers: dict[str, str], path: str) -> str:
            response = self.client.get(path, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            return str(response.json())

        definitions = "/api/virtual-things/definitions"
        self.assertIn("urn:virtual:lamp", ids(self._key("alpha"), definitions))
        self.assertNotIn("urn:virtual:lamp", ids(self._key("beta"), definitions))
        # The virtual servient serves every tenant's virtual Things.
        servient = {
            "X-Registry-Service": "virtual_servient",
            "X-Registry-Service-Token": _SERVICE_TOKEN,
        }
        self.assertIn("urn:virtual:lamp", ids(servient, "/api/virtual-things/servient/definitions"))
