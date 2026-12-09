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

from wotbot.virtual_things.db import VirtualThing
from wotbot.agent_api.runtime import AgentRuntime
from wotbot.api_keys.router import router as api_keys_router
from wotbot.api_keys.service import ApiKeyManagementService
from wotbot.api_keys.store import create_api_key
from wotbot.auth.models import User
from wotbot.auth.actor import Actor, current_actor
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
            connection.execute(
                "TRUNCATE api_keys, things, discovery_source_credentials, discovery_sources, "
                "search_index_chunks, thing_credentials, users, virtual_things, "
                "thing_event_outbox, threads CASCADE"
            )
            connection.execute("DELETE FROM tenants WHERE id <> 'default'")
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
                tenant_id=tenant_id,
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

    def test_platform_managers_can_issue_keys_for_any_tenant(self) -> None:
        admin = User(user_id="admin", scopes=None, tenant_id="default")
        with self.sessions() as session:
            record, _ = ApiKeyManagementService(session).create_for_user(
                user=admin, name="uco", scopes=["things:read"], tenant_id="alpha"
            )
            self.assertEqual(record.tenant_id, "alpha")
            with self.assertRaises(HTTPException) as unknown:
                ApiKeyManagementService(session).create_for_user(
                    user=admin, name="x", scopes=["things:read"], tenant_id="gamma"
                )
            self.assertEqual(unknown.exception.status_code, 422)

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
            ["urn:test:alpha-lamp", "urn:test:beta-lamp", "urn:test:default-lamp"],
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
        # The servient reads every tenant; what it writes belongs to the tenant
        # of the virtual Thing definition, not to the default tenant.
        thing_id = "urn:virtual:alpha-lamp"
        with tenant_scope("alpha"), self.sessions() as session:
            session.add(VirtualThing(id=thing_id, title="Lamp", abstract_td={"title": "Lamp"}))
            session.commit()
        client = self._client()
        servient = {
            "X-Registry-Service": "virtual_servient",
            "X-Registry-Service-Token": _SERVIENT_TOKEN,
        }

        response = client.put(f"/api/things/{thing_id}", headers=servient, json=_td(thing_id))
        self.assertEqual(response.status_code, 200, response.text)
        stray = client.put("/api/things/urn:nowhere", headers=servient, json=_td("urn:nowhere"))
        self.assertEqual(stray.status_code, 422, stray.text)
        self.assertEqual(
            client.delete(f"/api/things/{thing_id}", headers=servient).status_code, 200
        )

        with all_tenants_scope(), self.sessions() as session:
            events = session.execute(
                text("SELECT payload_json FROM thing_event_outbox ORDER BY id")
            ).scalars()
            self.assertEqual(
                [(e["eventType"], e["tenantId"]) for e in events],
                [("create", "alpha"), ("remove", "alpha")],
            )

    def test_me_reports_the_tenant(self) -> None:
        client = self._client()
        response = client.get("/api/me", headers=self._bearer(self._key("beta", ["things:read"])))
        self.assertEqual(response.json()["tenant_id"], "beta")

    def test_tenant_registry_requires_the_platform_scope(self) -> None:
        client = self._client()
        manager = self._bearer(self._key("default", ["platform:manage", "keys:manage"]))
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
        self.assertEqual(key.status_code, 201, key.text)
        self.assertEqual(key.json()["key"]["tenant_id"], "energie")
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

    # -- use-case guidance ---------------------------------------------------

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
            self.assertEqual(
                tenant_guidance(), "## Use-case guidance: Energie\nNenne Werte in kWh."
            )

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
        entries = secrets["urn:test:alpha-lamp"]["entries"]
        self.assertEqual([entry["credentials"]["username"] for entry in entries], ["a"])

    # -- API key management ------------------------------------------------------

    def test_keys_are_listed_and_revoked_within_the_tenant(self) -> None:
        # One user ID owns keys in several tenants, like a platform admin does.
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
        self.assertEqual(sent, ["urn:test:alpha-lamp"])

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
                return {"exists": namespace is not None, "namespace": namespace}
            if path == "/runtime/remove-subscription":
                removed.append(payload["subscription_id"])
                return {"removed": True}
            raise AssertionError(path)

        streamed: list[set[str]] = []

        async def stream(_request, *, subscription_ids, **_kwargs):
            streamed.append(subscription_ids)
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

    def test_platform_managers_can_pick_the_tenant_per_request(self) -> None:
        for tenant_id in ("alpha", "beta"):
            with tenant_scope(tenant_id), self.sessions() as session:
                create_thing(session, _td(f"urn:test:{tenant_id}-lamp"))
                session.commit()
        client = self._client()
        manager = self._bearer(self._key("default", ["things:read", "platform:manage"]))

        beta = self._things_with_header(client, manager, "beta")
        self.assertEqual(beta.status_code, 200, beta.text)
        self.assertEqual([item["id"] for item in beta.json()["items"]], ["urn:test:beta-lamp"])
        self.assertEqual(self._thing_ids(client, manager), [])
        profile = client.get("/api/tenant", headers={**manager, "X-WoTBot-Tenant": "beta"})
        self.assertEqual(profile.json()["id"], "beta")

    def test_keys_are_made_in_the_tenant_the_manager_picked(self) -> None:
        client = self._client()
        manager = self._bearer(
            self._key("default", ["keys:manage", "platform:manage", "things:read"])
        )
        in_alpha = {**manager, "X-WoTBot-Tenant": "alpha"}

        created = client.post(
            "/api/keys", headers=in_alpha, json={"name": "ops", "scopes": ["things:read"]}
        )
        self.assertEqual(created.status_code, 201, created.text)
        key = created.json()["key"]
        self.assertEqual(key["tenant_id"], "alpha")
        listed = client.get("/api/keys", headers=in_alpha).json()["items"]
        self.assertIn(key["id"], [item["id"] for item in listed])

    def test_picking_a_tenant_is_refused_without_the_platform_scope(self) -> None:
        client = self._client()
        alpha = self._bearer(self._key("alpha", ["things:read"]))
        manager = self._bearer(self._key("default", ["things:read", "platform:manage"]))

        self.assertEqual(self._things_with_header(client, alpha, "beta").status_code, 403)
        self.assertEqual(self._things_with_header(client, manager, "gamma").status_code, 404)
        self.assertEqual(self._things_with_header(client, manager, "Not Valid").status_code, 422)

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

        created = client.post("/threads", headers={"X-WoTBot-Tenant": "alpha"}, json={})
        self.assertEqual(created.status_code, 200, created.text)
        thread_id = created.json()["id"]

        self.assertIn(thread_id, thread_ids("alpha"))
        self.assertNotIn(thread_id, thread_ids("beta"))
        self.assertNotIn(thread_id, thread_ids(None))
