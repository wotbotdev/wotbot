"""Jobs, panels and virtual Things stay inside their tenant, on Postgres."""

from __future__ import annotations

import os
import unittest
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from wotbot.api_keys.store import create_api_key
from wotbot.core.config import get_settings
from wotbot.core.database import (
    get_connection_pool,
    get_session_factory,
    get_sqlalchemy_engine,
    init_db,
)
from wotbot.core.settings import Settings
from wotbot.jobs.executor import JobExecutor
from wotbot.jobs.schemas import CreateJobRequest
from wotbot.jobs.stores import JobStore
from wotbot.panels.router import router as panels_router
from wotbot.tenants import tenant_scope
from wotbot.tenants.store import create_tenant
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
            connection.execute(
                "TRUNCATE api_keys, users, threads, jobs, panels, panel_data, "
                "virtual_things CASCADE"
            )
            connection.execute("DELETE FROM tenants WHERE id <> 'default'")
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

        # Panel hosts render by ID through the UI server's platform credential,
        # without knowing the tenant.
        with self.sessions() as session:
            _, raw = create_api_key(
                session, user_id="ui", name="ui", scopes=["things:read", "platform:manage"]
            )
        rendered = self.client.get(
            f"/api/panels/{panel_id}/render", headers={"Authorization": f"Bearer {raw}"}
        )
        self.assertEqual(rendered.status_code, 200, rendered.text)
        self.assertIn("lamp", rendered.text)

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
