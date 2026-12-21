"""Tenant registry, API key binding and per-request isolation on Postgres."""

from __future__ import annotations

import asyncio
import os
import unittest
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from tests.tenant_helpers import reset_tenants
from wotbot.agent_api.runtime import AgentRuntime
from wotbot.api_keys.router import router as api_keys_router
from wotbot.api_keys.service import ApiKeyManagementService
from wotbot.api_keys.store import create_api_key
from wotbot.auth.actor import Actor, current_actor
from wotbot.auth.models import User
from wotbot.auth.providers import get_agent_principal, get_api_key_user_from_token
from wotbot.auth.router import router as me_router
from wotbot.catalog.credentials.router import router as credentials_router
from wotbot.catalog.credentials.service import CredentialService
from wotbot.catalog.models import Thing
from wotbot.catalog.router import router as things_router
from wotbot.catalog.sharing import Share, replace_shares
from wotbot.catalog.store import create_thing
from wotbot.core.config import get_settings
from wotbot.core.database import (
    get_connection_pool,
    get_session_factory,
    get_sqlalchemy_engine,
    init_db,
)
from wotbot.tenants import (
    InvalidTenantIdError,
    all_tenants_scope,
    current_tenant_id,
    tenant_scope,
)
from wotbot.tenants.router import router as tenants_router
from wotbot.tenants.store import (
    TenantConflictError,
    TenantNotEmptyError,
    create_tenant,
    delete_tenant,
    get_tenant,
    list_tenants,
)
from wotbot.virtual_things.db import VirtualThing

pytestmark = pytest.mark.skipif(
    not os.getenv("WOTBOT_TEST_DATABASE_URL"),
    reason="WOTBOT_TEST_DATABASE_URL is required for Postgres tenant tests",
)

_SERVICE_TOKEN = "test-runtime-registry-token"
_SERVIENT_TOKEN = "test-servient-registry-token"
_ENV = {
    "WOT_RUNTIME_REGISTRY_TOKEN": _SERVICE_TOKEN,
    "VIRTUAL_SERVIENT_REGISTRY_TOKEN": _SERVIENT_TOKEN,
}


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


class TenantAccessTestCase(unittest.TestCase):
    def setUp(self) -> None:
        names = ("REGISTRY_DATABASE_URL", *_ENV)
        self._saved_env = {name: os.environ.get(name) for name in names}
        os.environ["REGISTRY_DATABASE_URL"] = os.environ["WOTBOT_TEST_DATABASE_URL"]
        os.environ.update(_ENV)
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

    def tearDown(self) -> None:
        _close_cached_handles()
        for name, value in self._saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        get_settings.cache_clear()

    # -- helpers -----------------------------------------------------------

    def _key(self, tenant_id: str, scopes: list[str]) -> str:
        with self.sessions() as session:
            _, raw_key = create_api_key(
                session,
                user_id="admin",
                name=f"{tenant_id} key",
                scopes=scopes,
                tenant_id=None if scopes == ["platform:manage"] else tenant_id,
            )
            return raw_key

    def _client(self) -> TestClient:
        app = FastAPI()
        routers = (things_router, me_router, tenants_router, api_keys_router, credentials_router)
        for router in routers:
            app.include_router(router)
        return TestClient(app)

    @staticmethod
    def _bearer(raw_key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {raw_key}"}

    def _thing_ids(self, client: TestClient, headers: dict[str, str]) -> list[str]:
        response = client.get("/api/things", headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        return sorted(item["id"] for item in response.json()["items"])

    def test_platform_policy_enforcement_and_reactivation(self):
        from wotbot.agent.tool_access import tool_allowed
        from wotbot.tenants.policy import FEATURES, activate

        admin = self._bearer(self._key("default", ["platform:manage"]))
        key = self._key("alpha", ["tenant:manage", "things:read"])
        member = self._bearer(key)
        client = self._client()
        path = "/api/tenants/alpha"
        self.assertEqual(
            client.patch(
                "/api/tenant", json={"features": {"panels": False}}, headers=member
            ).status_code,
            422,
        )
        self.assertEqual(
            client.patch(path, json={"status": "suspended"}, headers=member).status_code, 403
        )
        self.assertEqual(client.get("/api/inference-profiles", headers=member).status_code, 403)
        for invalid in [
            {"features": {"alien": True}},
            {"inference_profile": "missing"},
            {"status": "deleted"},
        ]:
            self.assertEqual(client.patch(path, json=invalid, headers=admin).status_code, 422)
        self.assertEqual(
            client.patch(
                "/api/tenants/default", json={"status": "suspended"}, headers=admin
            ).status_code,
            422,
        )
        features = dict.fromkeys(FEATURES, False)
        self.assertEqual(
            client.patch(path, json={"features": features}, headers=admin).status_code, 200
        )
        self.assertEqual(client.get("/api/me", headers=member).json()["features"], features)
        self.assertEqual(
            client.patch(path, json={"features": {"panels": True}}, headers=admin).json()[
                "features"
            ],
            {**features, "panels": True},
        )

        async def verify(tenant_id):
            with tenant_scope(tenant_id):
                await activate()
                for name in (
                    "discover_external",
                    "wot_invoke_action",
                    "run_code",
                    "create_analysis_job",
                    "list_jobs",
                    "create_virtual_thing",
                ):
                    self.assertEqual(tool_allowed(name), tenant_id == "beta", name)
                self.assertTrue(tool_allowed("things_get"))
                self.assertTrue(tool_allowed("create_web_interface"))

        async def both():
            await asyncio.gather(verify("alpha"), verify("beta"))

        asyncio.run(both())
        principal = get_api_key_user_from_token(key, session_factory=self.sessions)
        self.assertEqual(
            client.patch(path, json={"status": "suspended"}, headers=admin).status_code, 200
        )
        self.assertIsNone(get_agent_principal(principal.api_key_id, session_factory=self.sessions))
        self.assertEqual(client.get("/api/me", headers=member).status_code, 401)
        self.assertEqual(
            client.get("/api/me", headers={**admin, "X-WoTBot-Tenant": "alpha"}).status_code, 403
        )
        self.assertEqual(
            client.patch(path, json={"status": "active"}, headers=admin).status_code, 200
        )
        self.assertEqual(client.get("/api/me", headers=member).status_code, 200)

    def test_suspension_filters_scheduler_and_invalidates_queued_runs(self):
        from unittest.mock import AsyncMock, Mock

        from wotbot.jobs.executor import JobExecutor
        from wotbot.jobs.resources.manager import JobResourceManager
        from wotbot.jobs.schedule import scheduled_task_for_job
        from wotbot.jobs.schemas import CreateJobRequest
        from wotbot.jobs.stores import JobStore

        admin = self._bearer(self._key("default", ["platform:manage"]))
        client = self._client()
        repo = JobStore()
        schedules = AsyncMock()
        client.app.state.run_registry = Mock()
        client.app.state.agent_runtime = SimpleNamespace(subscriptions=AsyncMock())
        client.app.state.service = JobResourceManager(
            repo=repo, runtime_client=AsyncMock(), schedule_manager=schedules, record_store=Mock()
        )
        request = CreateJobRequest.model_validate(
            {
                "name": "summary",
                "created_from_thread_id": "thread",
                "action": {"kind": "prompt", "prompt": "Summarize"},
                "trigger": {
                    "kind": "time",
                    "schedule": {"kind": "interval", "interval_seconds": 60},
                },
                "output": {"kind": "narrative"},
            }
        )

        def create(name):
            with tenant_scope(name):
                return asyncio.run(repo.create_job(request, next_run_at=None, subscription_id=None))

        def scheduled():
            return {job.id: job for job in asyncio.run(repo.list_enabled_time_jobs())}

        def patch(body):
            response = client.patch("/api/tenants/alpha", headers=admin, json=body)
            self.assertEqual(response.status_code, 200, response.text)

        alpha, beta = create("alpha"), create("beta")
        queued = scheduled_task_for_job(alpha).kwargs
        worker = JobExecutor(get_settings(), repo=repo)
        self.assertEqual(set(scheduled()), {alpha.id, beta.id})
        patch({"status": "suspended"})
        schedules.remove_job.assert_awaited_once_with(alpha.id)
        schedules.add_job.assert_not_awaited()
        client.app.state.run_registry.cancel.assert_called_once_with(alpha.job_thread_id)
        client.app.state.agent_runtime.subscriptions.sweep.assert_awaited_once()
        self.assertEqual(set(scheduled()), {beta.id})
        self.assertFalse(asyncio.run(worker.run_job(**queued))["ok"])
        patch({"status": "active"})
        self.assertEqual(schedules.add_job.await_args.args[0].id, alpha.id)
        self.assertEqual(set(scheduled()), {alpha.id, beta.id})
        self.assertEqual(scheduled()[beta.id].queue_revision, 0)
        self.assertNotEqual(scheduled_task_for_job(scheduled()[alpha.id]).kwargs, queued)
        # Simulate the worker reading a job before suspension and taking its
        # row lock only after reactivation. Neither source may start a run.
        from unittest.mock import patch as mock_patch

        with mock_patch.object(repo, "get_job", return_value=alpha):
            for source in ("time", "user_reply"):
                stale = {**queued["trigger"], "source": source}
                self.assertIn(
                    "queued before", asyncio.run(worker.run_job(alpha.id, stale))["error"]
                )
        with tenant_scope("alpha"):
            self.assertEqual(asyncio.run(repo.count_job_runs(alpha.id)), 0)
        patch({"features": {"automation": False}})
        self.assertEqual(set(scheduled()), {beta.id})
        patch({"features": {"automation": True}})
        self.assertEqual(set(scheduled()), {alpha.id, beta.id})

    def test_policy_sync_retries_and_only_acknowledges_the_revision_it_applied(self):
        from unittest.mock import AsyncMock
        from wotbot.tenants.reconciliation import retry_pending
        from wotbot.tenants.store import update_tenant

        client = self._client()
        admin = self._bearer(self._key("default", ["platform:manage"]))
        path = "/api/tenants/alpha"
        sync = AsyncMock(side_effect=RuntimeError("Redis unavailable"))
        client.app.state.service = SimpleNamespace(reconcile_tenant=sync)
        response = client.patch(path, headers=admin, json={"features": {"automation": False}})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["sync_pending"])
        self.assertFalse(response.json()["features"]["automation"])
        sync.assert_awaited_once_with("alpha")

        async def edit_while_syncing(tenant_id):
            with self.sessions() as session:
                update_tenant(session, tenant_id, features={"automation": True})
                session.commit()

        sync.side_effect = edit_while_syncing
        asyncio.run(retry_pending(client.app.state))
        self.assertTrue(client.get(path, headers=admin).json()["sync_pending"])
        sync.side_effect = None
        asyncio.run(retry_pending(client.app.state))
        record = client.get(path, headers=admin).json()
        self.assertFalse(record["sync_pending"])
        self.assertTrue(record["features"]["automation"])
        asyncio.run(retry_pending(client.app.state))
        self.assertEqual(sync.await_count, 3)

    def test_offboarding_excludes_concurrent_thread_creation(self):
        from sqlalchemy.exc import OperationalError, IntegrityError
        from wotbot.threads.models import Thread

        def insert_thread():
            with tenant_scope("alpha"), self.sessions() as session:
                session.execute(text("SET LOCAL lock_timeout = '250ms'"))
                session.add(
                    Thread(id="racing-chat", created_at="2026-01-01", updated_at="2026-01-01")
                )
                session.commit()

        with self.sessions() as deleting:
            self.assertTrue(delete_tenant(deleting, "alpha"))
            with self.assertRaises(OperationalError) as waiting:
                insert_thread()
            self.assertEqual(waiting.exception.orig.sqlstate, "55P03")
            deleting.commit()
        with self.assertRaises(IntegrityError) as orphan:
            insert_thread()
        self.assertEqual(orphan.exception.orig.sqlstate, "23503")
        with self.sessions() as session:
            create_tenant(session, tenant_id="alpha", title="New tenant")
            session.commit()
            self.assertIsNone(session.get(Thread, "racing-chat"))

    def test_offboarding_removes_revoked_key_and_hidden_threads(self):
        from unittest.mock import AsyncMock, patch
        import httpx

        from wotbot.agent_api.store import TaskStore
        from wotbot.api_keys.models import ApiKey
        from wotbot.core.time import utc_now
        from wotbot.threads.models import Thread

        admin = self._bearer(self._key("default", ["platform:manage"]))
        key = self._key("alpha", ["agent:invoke"])
        owner = get_api_key_user_from_token(key, session_factory=self.sessions).api_key_id
        store = TaskStore(session_factory=self.sessions)
        with self.sessions() as session:
            ids = [
                store._context(session, owner, None, utc_now(), family)[0]
                for family in ("assistant", "raw")
            ]
            for tid in ids:
                self.assertEqual(session.get(Thread, tid).tenant_id, "alpha")
            session.get(ApiKey, owner).is_active = False
            session.commit()
        client = self._client()
        saver = AsyncMock()
        client.app.state.checkpointer = saver
        registry = AsyncMock()
        client.app.state.run_registry = registry
        with patch("wotbot.clients.code_executor.CodeExecutorClient.delete_session") as close:
            close.side_effect = [None, httpx.ConnectError("unavailable")]
            failed = client.delete("/api/tenants/alpha", headers=admin)
            self.assertEqual(failed.status_code, 503)
            self.assertCountEqual(
                [c.args[0] for c in registry.cancel_and_wait.await_args_list], ids
            )
            saver.adelete_thread.assert_not_awaited()
            with self.sessions() as session:
                self.assertIsNotNone(get_tenant(session, "alpha"))
                for tid in ids:
                    self.assertIsNotNone(session.get(Thread, tid))
            close.reset_mock(side_effect=True)
            response = client.delete("/api/tenants/alpha", headers=admin)
            self.assertEqual(response.status_code, 204, response.text)
            self.assertCountEqual([c.args[0] for c in close.await_args_list], ids)
        self.assertCountEqual([c.args[0] for c in saver.adelete_thread.await_args_list], ids)
        with self.sessions() as session:
            for tid in ids:
                self.assertIsNone(session.get(Thread, tid))
            self.assertIsNone(session.get(ApiKey, owner))

    def test_profile_credentials_index_rebuild_and_query_isolation(self):
        from unittest.mock import patch

        from wotbot.search.embeddings import OpenAIEmbeddingsAdapter
        from wotbot.search.service import ThingSearchService
        from wotbot.tenants.policy import activate
        from wotbot.tenants.profiles import Profile, tenant_settings
        from wotbot.thing_indexer.profiles import TenantIndexer

        settings = get_settings().model_copy(
            update={"openai_api_key": "base", "openai_embedding_api_key": "base"}
        )
        admin = self._bearer(self._key("default", ["platform:manage"]))
        client = self._client()
        names = ("alpha", "beta")
        registry = {
            name: Profile.model_validate(
                {
                    "llm": {
                        "model": f"llm-{name}",
                        "base_url": f"https://{name}.example/v1",
                        "api_key_env": f"CHAT_{name}",
                    },
                    "embeddings": {
                        "model": f"embed-{name}",
                        "base_url": f"https://embed-{name}.example/v1",
                        "api_key_env": f"EMB_{name}",
                    },
                }
            )
            for name in names
        }
        secrets = {
            f"{role}_{name}": f"secret-{role}-{name}" for name in names for role in ("CHAT", "EMB")
        }
        calls = []

        async def summarize(client, *, model, thing_td):
            name = current_tenant_id()
            calls.append((model, client.api_key, thing_td["id"]))
            return f"Document for {name}"

        async def embed(adapter, text):
            calls.append((adapter._model, adapter._async_client.api_key, text))
            return [1.0] * settings.SEARCH_VECTOR_DIMENSIONS

        async def documents(adapter, texts):
            return [await embed(adapter, text) for text in texts]

        async def exercise():
            search = ThingSearchService(settings)
            indexer = TenantIndexer(settings)

            async def query(name):
                with tenant_scope(name):
                    await activate()
                    selected = tenant_settings(settings)
                    self.assertEqual(selected.OPENAI_MODEL, f"llm-{name}")
                    self.assertEqual(selected.OPENAI_API_KEY, f"secret-CHAT-{name}")
                    return await search.search(name)

            try:
                with self.assertRaises(HTTPException) as pending:
                    await query("alpha")
                self.assertEqual(pending.exception.status_code, 503)
                self.assertFalse(calls)
                await indexer.reconcile()
                results = await asyncio.gather(*(query(name) for name in names))
                for name, items in zip(names, results, strict=True):
                    self.assertEqual([item["id"] for item in items], [f"urn:test:{name}"])
                    self.assertIn((f"llm-{name}", f"secret-CHAT-{name}", f"urn:test:{name}"), calls)
                    self.assertIn((f"embed-{name}", f"secret-EMB-{name}", name), calls)
            finally:
                await search.close()
                await indexer.close()

        with (
            patch.dict(os.environ, secrets),
            patch("wotbot.tenants.profiles.profiles", return_value=registry),
            patch("wotbot.tenants.router.profiles", return_value=registry),
            patch("wotbot.thing_indexer.service.generate_summary", summarize),
            patch.object(OpenAIEmbeddingsAdapter, "aembed_documents", documents),
            patch.object(OpenAIEmbeddingsAdapter, "aembed_query", embed),
        ):
            listing = client.get("/api/inference-profiles", headers=admin)
            self.assertNotIn("secret", listing.text)
            self.assertNotIn("example", listing.text)
            self.assertNotIn("api_key", listing.text)
            for name in names:
                with tenant_scope(name), self.sessions() as session:
                    create_thing(session, _td(f"urn:test:{name}"))
                    session.commit()
                response = client.patch(
                    f"/api/tenants/{name}", json={"inference_profile": name}, headers=admin
                )
                self.assertEqual(response.json()["index_status"], "pending")
            asyncio.run(exercise())
            response = client.patch(
                "/api/tenants/alpha", json={"inference_profile": None}, headers=admin
            )
            self.assertIsNone(response.json()["inference_profile"])
            self.assertEqual(response.json()["index_status"], "pending")

    # -- registry ----------------------------------------------------------

    def test_registry_lists_creates_and_rejects_duplicates(self) -> None:
        with self.sessions() as session:
            self.assertEqual(
                [record.id for record in list_tenants(session)], ["alpha", "beta", "default"]
            )
            with self.assertRaises(TenantConflictError):
                create_tenant(session, tenant_id="alpha", title="Again")
            session.rollback()
            with self.assertRaises(InvalidTenantIdError):
                create_tenant(session, tenant_id="Not Valid", title="Bad")

    def test_only_empty_non_default_tenants_can_be_deleted(self) -> None:
        self._key("alpha", ["things:read"])
        with self.sessions() as session:
            with self.assertRaises(ValueError):
                delete_tenant(session, "default")
            with self.assertRaisesRegex(TenantNotEmptyError, "1 API keys"):
                delete_tenant(session, "alpha")
            self.assertTrue(delete_tenant(session, "beta"))
            self.assertFalse(delete_tenant(session, "beta"))
            session.commit()
            self.assertIsNone(get_tenant(session, "beta"))

    def test_tenants_with_jobs_panels_or_virtual_things_are_kept_and_chats_go_with_them(
        self,
    ) -> None:
        from wotbot.jobs.db import JobRecord
        from wotbot.panels.models import Panel
        from wotbot.threads.models import Thread

        with tenant_scope("beta"), self.sessions() as session:
            session.add(VirtualThing(id="urn:virtual:beta", title="V", abstract_td={}))
            session.add(
                Thread(
                    id="beta-chat", title="Chat", created_at="2026-01-01", updated_at="2026-01-01"
                )
            )
            session.commit()
        with self.sessions() as session:
            with self.assertRaisesRegex(TenantNotEmptyError, "1 virtual Things"):
                delete_tenant(session, "beta")
        with tenant_scope("beta"), self.sessions() as session:
            session.execute(text("DELETE FROM virtual_things"))
            session.commit()
        # Jobs and panels are counted the same way.
        with self.sessions() as session, all_tenants_scope():
            for model in (JobRecord, Panel):
                count = session.scalar(
                    select(func.count()).select_from(model).where(model.tenant_id == "beta")
                )
                self.assertEqual(count, 0)

            self.assertTrue(delete_tenant(session, "beta"))
            session.commit()
            self.assertIsNone(session.get(Thread, "beta-chat"))

    # -- key creation rules --------------------------------------------------

    def test_platform_managers_cannot_issue_tenant_keys(self):
        admin = User(user_id="root", scopes=["platform:manage"])
        with self.sessions() as session, self.assertRaises(HTTPException) as error:
            ApiKeyManagementService(session).create_for_user(
                user=admin, name="test", scopes=["things:read"], tenant_id="alpha"
            )
        self.assertEqual(error.exception.status_code, 403)

    def test_other_keys_stay_in_their_own_tenant(self) -> None:
        alpha_admin = User(
            user_id="alpha-admin",
            scopes=["keys:manage", "things:read"],
            tenant_id="alpha",
        )
        with self.sessions() as session:
            service = ApiKeyManagementService(session)
            record, _ = service.create_for_user(user=alpha_admin, name="k", scopes=["things:read"])
            self.assertEqual(record.tenant_id, "alpha")
            with self.assertRaises(HTTPException) as escape:
                service.create_for_user(
                    user=alpha_admin, name="k", scopes=["things:read"], tenant_id="beta"
                )
            self.assertEqual(escape.exception.status_code, 403)

    def test_keys_resolve_to_their_tenant(self) -> None:
        raw_key = self._key("alpha", ["agent:invoke"])
        user = get_api_key_user_from_token(raw_key, session_factory=self.sessions)
        self.assertEqual(user.tenant_id, "alpha")
        principal = get_agent_principal(user.api_key_id, session_factory=self.sessions)
        self.assertEqual(principal.tenant_id, "alpha")

    # -- per-request isolation over HTTP -----------------------------------

    def test_requests_only_see_their_tenant(self) -> None:
        for tenant_id in ("default", "alpha", "beta"):
            with tenant_scope(tenant_id), self.sessions() as session:
                create_thing(session, _td(f"urn:test:{tenant_id}-lamp"))
                # Readable by every key of the tenant (read-only keys need a share).
                replace_shares(
                    session, f"urn:test:{tenant_id}-lamp", [Share(None, "view")], created_by=None
                )
                session.commit()

        client = self._client()
        alpha = self._bearer(self._key("alpha", ["things:read"]))
        default = self._bearer(self._key("default", ["things:read"]))
        service = {"X-Registry-Service": "wot_runtime", "X-Registry-Service-Token": _SERVICE_TOKEN}

        self.assertEqual(self._thing_ids(client, alpha), ["urn:test:alpha-lamp"])
        self.assertEqual(self._thing_ids(client, default), ["urn:test:default-lamp"])
        self.assertEqual(
            self._thing_ids(client, service),
            [
                f"urn:wotbot:thing:{tenant_id}:urn:test:{tenant_id}-lamp"
                for tenant_id in ("alpha", "beta", "default")
            ],
        )
        response = client.get("/api/things/urn:test:beta-lamp", headers=alpha)
        self.assertEqual(response.status_code, 404)

    def test_writes_land_in_the_key_tenant(self) -> None:
        client = self._client()
        alpha = self._bearer(self._key("alpha", ["things:read", "things:write"]))
        response = client.post("/api/things", headers=alpha, json=_td("urn:test:new"))
        self.assertEqual(response.status_code, 201, response.text)

        with all_tenants_scope(), self.sessions() as session:
            stored = session.scalar(select(Thing).where(Thing.id == "urn:test:new"))
            self.assertEqual(stored.tenant_id, "alpha")

    def test_the_servient_writes_virtual_things_in_their_own_tenant(self) -> None:
        # The servient works for every tenant. Its IDs say whose Thing it writes.
        thing_id = "urn:virtual:alpha-lamp"
        internal = f"urn:wotbot:thing:alpha:{thing_id}"
        with tenant_scope("alpha"), self.sessions() as session:
            session.add(VirtualThing(id=thing_id, title="Lamp", abstract_td={"title": "Lamp"}))
            session.commit()
        client = self._client()
        servient = {
            "X-Registry-Service": "virtual_servient",
            "X-Registry-Service-Token": _SERVIENT_TOKEN,
        }

        response = client.put(f"/api/things/{internal}", headers=servient, json=_td(internal))
        self.assertEqual(response.status_code, 200, response.text)
        # One without a definition, one without its tenant, one in another tenant.
        for stray in (
            "urn:wotbot:thing:alpha:urn:nowhere",
            thing_id,
            internal.replace("alpha", "beta", 1),
        ):
            refused = client.put(f"/api/things/{stray}", headers=servient, json=_td(stray))
            self.assertEqual(refused.status_code, 422, refused.text)
        self.assertEqual(
            client.delete(f"/api/things/{internal}", headers=servient).status_code, 200
        )

        with all_tenants_scope(), self.sessions() as session:
            events = session.execute(
                text("SELECT payload_json FROM thing_event_outbox ORDER BY id")
            ).scalars()
            self.assertEqual(
                [(e["eventType"], e["tenantId"], e["id"]) for e in events],
                [("create", "alpha", thing_id), ("remove", "alpha", thing_id)],
            )

    def test_me_reports_the_tenant(self) -> None:
        client = self._client()
        response = client.get("/api/me", headers=self._bearer(self._key("beta", ["things:read"])))
        self.assertEqual(response.json()["tenant_id"], "beta")

    def test_tenant_registry_requires_the_platform_scope(self) -> None:
        client = self._client()
        manager = self._bearer(self._key("default", ["platform:manage"]))
        plain = self._bearer(self._key("alpha", ["things:read"]))

        self.assertEqual(client.get("/api/tenants", headers=plain).status_code, 403)
        created = client.post(
            "/api/tenants", headers=manager, json={"id": "energie", "title": "Energie"}
        )
        self.assertEqual(created.status_code, 201, created.text)
        key = client.post(
            "/api/keys",
            headers=manager,
            json={"name": "uco", "scopes": ["keys:manage"], "tenant_id": "energie"},
        )
        self.assertEqual(key.status_code, 403)
        self.assertEqual(
            client.post(
                "/api/tenants/energie/admins", headers=manager, json={"email": "ops@example.org"}
            ).status_code,
            201,
        )
        self.assertEqual(client.delete("/api/tenants/energie", headers=manager).status_code, 409)

    # -- agent runs (A2A and MCP) -------------------------------------------

    def test_agent_runs_bind_the_invoking_key_tenant_and_rights(self) -> None:
        raw_key = self._key("beta", ["agent:invoke", "things:read"])
        owner = get_api_key_user_from_token(raw_key, session_factory=self.sessions).api_key_id
        runtime = SimpleNamespace(store=SimpleNamespace(session_factory=self.sessions))

        async def run(task_owner: str) -> tuple[str, Actor | None]:
            await AgentRuntime._bind_owner(runtime, task_owner)
            return current_tenant_id(), current_actor()

        tenant_id, actor = asyncio.run(run(owner))
        self.assertEqual(tenant_id, "beta")
        self.assertEqual(actor.scopes, {"agent:invoke", "things:read"})
        self.assertEqual(actor.api_key_id, owner)
        with self.assertRaises(PermissionError):
            asyncio.run(run("revoked-or-unknown-key"))

    # -- tenant guidance -----------------------------------------------------

    def test_tenant_guidance_is_managed_through_the_api(self) -> None:
        from wotbot.tenants.prompting import invalidate_tenant_guidance, tenant_guidance

        invalidate_tenant_guidance()
        client = self._client()
        manager = self._bearer(self._key("default", ["platform:manage"]))

        created = client.post(
            "/api/tenants",
            headers=manager,
            json={"id": "energie", "title": "Energie", "prompt_extra": "Nenne Werte in kWh."},
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["prompt_extra"], "Nenne Werte in kWh.")
        with tenant_scope("energie"):
            self.assertEqual(tenant_guidance(), "## Tenant guidance: Energie\nNenne Werte in kWh.")

        changed = client.patch(
            "/api/tenants/energie", headers=manager, json={"prompt_extra": "Nenne Werte in MWh."}
        )
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(changed.json()["title"], "Energie")
        with tenant_scope("energie"):
            self.assertIn("MWh", tenant_guidance())
        with tenant_scope("alpha"):
            self.assertEqual(tenant_guidance(), "")

        missing = client.patch("/api/tenants/gamma", headers=manager, json={"title": "Gamma"})
        self.assertEqual(missing.status_code, 404)

    # -- own tenant (tenant admins) ------------------------------------------

    def test_tenant_admins_change_only_their_own_tenant(self) -> None:
        from wotbot.tenants.prompting import invalidate_tenant_guidance, tenant_guidance

        invalidate_tenant_guidance()
        client = self._client()
        admin = self._bearer(self._key("alpha", ["tenant:manage"]))

        changed = client.patch(
            "/api/tenant", headers=admin, json={"title": "Alpha Wohnen", "prompt_extra": "Duze."}
        )
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(changed.json()["id"], "alpha")
        self.assertEqual(client.get("/api/tenant", headers=admin).json()["title"], "Alpha Wohnen")
        with tenant_scope("alpha"):
            self.assertIn("Duze.", tenant_guidance())
        with self.sessions() as session:
            self.assertEqual(get_tenant(session, "beta").title, "Beta")

        # Anything across tenants stays platform administration.
        self.assertEqual(client.get("/api/tenants", headers=admin).status_code, 403)
        other = client.patch("/api/tenants/beta", headers=admin, json={"title": "Taken"})
        self.assertEqual(other.status_code, 403)
        picked = client.get("/api/tenant", headers={**admin, "X-WoTBot-Tenant": "beta"})
        self.assertEqual(picked.status_code, 403)

    def test_every_key_reads_its_tenant_but_only_tenant_admins_change_it(self) -> None:
        client = self._client()
        plain = self._bearer(self._key("beta", ["things:read"]))

        profile = client.get("/api/tenant", headers=plain)
        self.assertEqual(profile.status_code, 200, profile.text)
        self.assertEqual(profile.json()["id"], "beta")
        renamed = client.patch("/api/tenant", headers=plain, json={"title": "Mine"})
        self.assertEqual(renamed.status_code, 403)

    def test_tenant_admins_cannot_mint_platform_keys(self) -> None:
        client = self._client()
        admin = self._bearer(self._key("alpha", ["tenant:manage", "keys:manage"]))

        own = client.post(
            "/api/keys", headers=admin, json={"name": "ops", "scopes": ["tenant:manage"]}
        )
        self.assertEqual(own.status_code, 201, own.text)
        self.assertEqual(own.json()["key"]["tenant_id"], "alpha")
        platform = client.post(
            "/api/keys", headers=admin, json={"name": "root", "scopes": ["platform:manage"]}
        )
        self.assertEqual(platform.status_code, 403)

    def test_tenant_admins_set_branding_that_every_key_of_the_tenant_reads(self) -> None:
        client = self._client()
        admin = self._bearer(self._key("alpha", ["tenant:manage"]))
        member = self._bearer(self._key("alpha", ["things:read"]))
        branding = {"app_name": "Alpha Wohnen", "primary_color": "#0a7f5a"}

        changed = client.patch("/api/tenant", headers=admin, json={"branding": branding})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(client.get("/api/tenant", headers=member).json()["branding"], branding)

        # Other fields leave the branding alone; an empty object clears it.
        client.patch("/api/tenant", headers=admin, json={"title": "Alpha"})
        self.assertEqual(client.get("/api/tenant", headers=member).json()["branding"], branding)
        cleared = client.patch("/api/tenant", headers=admin, json={"branding": {}})
        self.assertEqual(cleared.json()["branding"], {})

        rejected = client.patch(
            "/api/tenant", headers=admin, json={"branding": {"logo_url": "http://x.test/l.png"}}
        )
        self.assertEqual(rejected.status_code, 422)
        with self.sessions() as session:
            self.assertEqual(get_tenant(session, "beta").branding, {})

    # -- per-Thing credentials -------------------------------------------------

    def test_credentials_belong_to_the_tenant_of_their_thing(self) -> None:
        with tenant_scope("alpha"), self.sessions() as session:
            create_thing(session, _td("urn:test:alpha-lamp"))
            session.commit()
        client = self._client()
        alpha = self._bearer(self._key("alpha", ["credentials:read", "credentials:write"]))
        beta = self._bearer(self._key("beta", ["credentials:read", "credentials:write"]))
        path = "/api/credentials/urn%3Atest%3Aalpha-lamp"
        secret = {"scheme": "basic", "credentials": {"username": "a", "password": "secret"}}

        stored = client.put(f"{path}/basic_sc", headers=alpha, json=secret)
        self.assertEqual(stored.status_code, 200, stored.text)

        # Another tenant can neither overwrite, list nor delete it, nor plant a
        # credential of its own that the runtime would use for alpha's Thing.
        planted = {"scheme": "basic", "credentials": {"username": "b", "password": "evil"}}
        self.assertEqual(
            client.put(f"{path}/basic_sc", headers=beta, json=planted).status_code, 404
        )
        self.assertEqual(
            client.put(f"{path}/other_sc", headers=beta, json=planted).status_code, 404
        )
        self.assertEqual(client.get(path, headers=beta).json(), {"items": []})
        self.assertEqual(client.delete(f"{path}/basic_sc", headers=beta).status_code, 404)

        listed = client.get(path, headers=alpha).json()["items"]
        self.assertEqual([item["security_name"] for item in listed], ["basic_sc"])
        with all_tenants_scope(), self.sessions() as session:
            secrets = CredentialService(session).get_runtime_secrets()
        self.assertEqual(list(secrets), ["urn:wotbot:thing:alpha:urn:test:alpha-lamp"])
        entries = secrets["urn:wotbot:thing:alpha:urn:test:alpha-lamp"]["entries"]
        self.assertEqual([entry["credentials"]["username"] for entry in entries], ["a"])

    # -- API key management ------------------------------------------------------

    def test_keys_are_listed_and_revoked_within_the_tenant(self) -> None:
        # A legacy external identifier can occur in several tenants.
        default_key = self._key("default", ["things:read"])
        alpha_manager = self._bearer(self._key("alpha", ["keys:manage"]))
        client = self._client()

        listed = client.get("/api/keys", headers=alpha_manager)
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual({item["tenant_id"] for item in listed.json()["items"]}, {"alpha"})

        default_user = get_api_key_user_from_token(default_key, session_factory=self.sessions)
        revoked = client.delete(f"/api/keys/{default_user.api_key_id}", headers=alpha_manager)
        self.assertEqual(revoked.status_code, 404)
        still_active = get_api_key_user_from_token(default_key, session_factory=self.sessions)
        self.assertIsNotNone(still_active)

    # -- WoT runtime proxy ----------------------------------------------------

    def test_the_runtime_only_operates_things_of_the_caller_tenant(self) -> None:
        from unittest.mock import AsyncMock, patch

        from wotbot.api.wot_runtime import router as runtime_router
        from wotbot.clients.wot_runtime import WotRuntimeClient

        for tenant_id in ("alpha", "beta"):
            with tenant_scope(tenant_id), self.sessions() as session:
                create_thing(session, _td(f"urn:test:{tenant_id}-lamp"))
                session.commit()
        app = FastAPI()
        app.include_router(runtime_router)
        client = TestClient(app)
        alpha = self._bearer(self._key("alpha", ["things:read", "things:operate", "things:write"]))
        runtime = AsyncMock(return_value={"success": True})

        def read(thing_id: str):
            return client.post(
                "/api/wot/runtime/read-property",
                headers=alpha,
                json={"thing_id": thing_id, "property_name": "on"},
            )

        with patch.object(WotRuntimeClient, "_request", runtime):
            own = read("urn:test:alpha-lamp")
            foreign = read("urn:test:beta-lamp")
            action = client.post(
                "/api/wot/runtime/invoke-action",
                headers=alpha,
                json={"thing_id": "urn:test:beta-lamp", "action_name": "toggle"},
            )

        self.assertEqual(own.status_code, 200, own.text)
        self.assertEqual(foreign.status_code, 404, foreign.text)
        self.assertEqual(action.status_code, 404, action.text)
        sent = [call.args[2]["thing_id"] for call in runtime.await_args_list]
        self.assertEqual(sent, ["urn:wotbot:thing:alpha:urn:test:alpha-lamp"])

    def test_subscriptions_belong_to_whoever_started_them(self) -> None:
        from unittest.mock import patch

        import wotbot.api.wot_runtime as runtime_api
        from wotbot.clients.wot_runtime import WotRuntimeClient

        with tenant_scope("alpha"), self.sessions() as session:
            create_thing(session, _td("urn:test:alpha-lamp"))
            session.commit()
        app = FastAPI()
        app.include_router(runtime_api.router)
        client = TestClient(app)
        scopes = ["things:read", "things:operate", "things:write"]
        ann, bob = (
            self._bearer(self._key("alpha", scopes)),
            self._bearer(self._key("alpha", scopes)),
        )

        namespaces: dict[str, str] = {}
        removed: list[str] = []

        async def runtime(_self, method, path, payload=None, **_kwargs):
            if path == "/runtime/subscribe-event":
                subscription_id = f"sub-{len(namespaces)}"
                namespaces[subscription_id] = payload["subscription_namespace"]
                return {"subscription": {"subscriptionId": subscription_id}}
            if path == "/runtime/subscription-status":
                namespace = namespaces.get(payload["subscription_id"])
                return {
                    "exists": namespace is not None,
                    "namespace": namespace,
                    "thingId": "urn:test:alpha-lamp",
                }
            if path == "/runtime/remove-subscription":
                removed.append(payload["subscription_id"])
                return {"removed": True}
            raise AssertionError(path)

        streamed: list[set[str]] = []

        async def stream(_request, *, subscription_ids, **_kwargs):
            streamed.append(set(subscription_ids))
            yield ": ok\n\n"

        def subscribe(headers):
            response = client.post(
                "/api/wot/runtime/subscribe-event",
                headers=headers,
                json={"thing_id": "urn:test:alpha-lamp", "event_name": "toggled"},
            )
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()["subscription"]["subscriptionId"]

        def remove(headers, subscription_id):
            return client.post(
                "/api/wot/runtime/remove-subscription",
                headers=headers,
                json={"subscription_id": subscription_id},
            ).json()

        with (
            patch.object(WotRuntimeClient, "_request", runtime),
            patch.object(runtime_api, "_event_stream", stream),
        ):
            anns, bobs = subscribe(ann), subscribe(bob)
            self.assertNotEqual(namespaces[anns], namespaces[bobs])
            self.assertTrue(namespaces[anns].startswith("key:alpha:"))

            self.assertEqual(remove(bob, anns), {"removed": False})
            client.get(f"/api/wot/runtime/events?subscriptions={anns},{bobs}", headers=bob)
            self.assertEqual(remove(ann, anns), {"removed": True})

        self.assertEqual(removed, [anns])
        self.assertEqual(streamed, [{bobs}])

    # -- tenant selection by the web UI ------------------------------------

    def _things_with_header(self, client, headers, tenant_id):
        return client.get("/api/things", headers={**headers, "X-WoTBot-Tenant": tenant_id})

    def test_platform_keys_have_no_workspace(self):
        client = self._client()
        manager = self._bearer(self._key("default", ["platform:manage"]))
        self.assertEqual(client.get("/api/me", headers=manager).json()["context"], "platform")
        for headers in (manager, {**manager, "X-WoTBot-Tenant": "alpha"}):
            for path in ("/api/tenant", "/api/keys", "/api/things"):
                self.assertEqual(client.get(path, headers=headers).status_code, 403)
            self.assertEqual(
                client.post(
                    "/api/keys", headers=headers, json={"name": "ops", "scopes": ["things:read"]}
                ).status_code,
                403,
            )
        alpha = self._bearer(self._key("alpha", ["things:read"]))
        self.assertEqual(self._things_with_header(client, alpha, "beta").status_code, 403)

    def test_ui_chat_threads_live_in_the_selected_tenant(self) -> None:
        from wotbot.auth.dependencies import ui_caller
        from wotbot.threads.routes import create_threads_router

        app = FastAPI()
        app.include_router(
            create_threads_router(
                get_checkpointer=lambda: None,
                authorize=ui_caller("agent:invoke"),
                get_graph=lambda: None,
                get_settings=lambda: None,
            )
        )
        client = TestClient(app)

        def thread_ids(tenant_id: str | None) -> list[str]:
            headers = {"X-WoTBot-Tenant": tenant_id} if tenant_id else {}
            response = client.get("/threads", headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            return [thread["id"] for thread in response.json()]

        for reserved in ("job:abc:run:xyz", "job-analysis:abc"):
            denied = client.post(
                "/threads", headers={"X-WoTBot-Tenant": "alpha"}, json={"id": reserved}
            )
            self.assertEqual(denied.status_code, 404)
        created = client.post("/threads", headers={"X-WoTBot-Tenant": "alpha"}, json={})
        self.assertEqual(created.status_code, 200, created.text)
        thread_id = created.json()["id"]

        self.assertIn(thread_id, thread_ids("alpha"))
        self.assertNotIn(thread_id, thread_ids("beta"))
        self.assertNotIn(thread_id, thread_ids(None))
