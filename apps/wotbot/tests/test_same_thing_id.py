"""Two tenants with a Thing of the same ID never notice or reach each other's.

On Postgres, through the routes and clients that people and the internal
services use. ``_internal`` spells out how those services name a Thing.
"""

from __future__ import annotations

import asyncio
import base64
import os
import tempfile
import unittest
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.tenant_helpers import reset_tenants
from wotbot.api.wot_runtime import router as runtime_router
from wotbot.api_keys.store import create_api_key
from wotbot.catalog.events.outbox import ThingEventOutbox
from wotbot.catalog.router import router as things_router
from wotbot.catalog.store import create_thing
from wotbot.clients.wot_runtime import WotRuntimeClient
from wotbot.core.config import get_settings
from wotbot.core.database import (
    get_connection_pool,
    get_session_factory,
    get_sqlalchemy_engine,
    init_db,
)
from wotbot.core.settings import Settings
from wotbot.discovery.routes import router as discovery_router
from wotbot.jobs.records.store import VirtualRecordStore
from wotbot.jobs.schemas import CreateJobRequest
from wotbot.jobs.stores import JobStore
from wotbot.jobs.stream import parse_runtime_stream_fields
from wotbot.rdf.api import _load_all_things
from wotbot.rdf.store import RdfStoreService
from wotbot.search.vector_store import SearchIndexDocument, SearchVectorStore
from wotbot.tenants import current_tenant_id, tenant_scope
from wotbot.tenants.store import create_tenant
from wotbot.virtual_things.cache import _CACHE
from wotbot.virtual_things.handler import HandlerRunResult, VirtualThingHandlerRunner
from wotbot.virtual_things.routes import router as virtual_things_router
from wotbot.virtual_things.store import VirtualThingStore

pytestmark = pytest.mark.skipif(
    not os.getenv("WOTBOT_TEST_DATABASE_URL"),
    reason="WOTBOT_TEST_DATABASE_URL is required for Postgres tenant tests",
)

LAMP = "urn:dev:lamp"
VIRTUAL = "virtual:things:shared"
_SCOPES = [
    "things:read",
    "things:write",
    "things:delete",
    "things:operate",
    "credentials:read",
    "credentials:write",
]
_RUNTIME = {"X-Registry-Service": "wot_runtime", "X-Registry-Service-Token": "runtime-token"}
_SERVIENT = {
    "X-Registry-Service": "virtual_servient",
    "X-Registry-Service-Token": "servient-token",
}
_ENV = {
    "WOT_RUNTIME_REGISTRY_TOKEN": "runtime-token",
    "VIRTUAL_SERVIENT_REGISTRY_TOKEN": "servient-token",
}


def _internal(tenant_id: str, thing_id: str) -> str:
    return f"urn:wotbot:thing:{tenant_id}:{thing_id}"


def _td(thing_id: str, title: str, **parts: Any) -> dict[str, Any]:
    return {
        "@context": "https://www.w3.org/2022/wot/td/v1.1",
        "id": thing_id,
        "title": title,
        "securityDefinitions": {"token_sc": {"scheme": "bearer"}},
        "security": "token_sc",
        **parts,
    }


def _close_cached_handles() -> None:
    if get_connection_pool.cache_info().currsize:
        get_connection_pool().close()
    get_connection_pool.cache_clear()
    get_session_factory.cache_clear()
    if get_sqlalchemy_engine.cache_info().currsize:
        get_sqlalchemy_engine().dispose()
    get_sqlalchemy_engine.cache_clear()


class SameThingIdTestCase(unittest.TestCase):
    def setUp(self) -> None:
        environment = {"REGISTRY_DATABASE_URL": os.environ["WOTBOT_TEST_DATABASE_URL"], **_ENV}
        mocked = patch.dict(os.environ, environment)
        mocked.start()
        self.addCleanup(mocked.stop)
        get_settings.cache_clear()
        _close_cached_handles()
        init_db()
        with get_connection_pool().connection() as connection:
            reset_tenants(connection)
            connection.commit()
        self.sessions = get_session_factory()
        with self.sessions() as session, session.begin():
            for tenant_id in ("alpha", "beta"):
                create_tenant(session, tenant_id=tenant_id, title=tenant_id)
        app = FastAPI()
        for router in (things_router, virtual_things_router, runtime_router, discovery_router):
            app.include_router(router)
        self.client = TestClient(app)
        self.alpha, self.beta = self._key("alpha"), self._key("beta")
        _CACHE.clear()

    def tearDown(self) -> None:
        # Migration tests downgrade, which two Things of one ID would prevent.
        with get_connection_pool().connection() as connection:
            reset_tenants(connection)
            connection.commit()
        _close_cached_handles()
        get_settings.cache_clear()

    def _key(self, tenant_id: str, scopes: list[str] = _SCOPES) -> dict[str, str]:
        with self.sessions() as session:
            _, raw = create_api_key(
                session, user_id="admin", name=tenant_id, scopes=scopes, tenant_id=tenant_id
            )
        return {"Authorization": f"Bearer {raw}"}

    def _call(self, method: str, path: str, headers, body=None, *, status: int = 200) -> Any:
        response = self.client.request(method, path, headers=headers, json=body)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def _lamps(self, **parts: Any) -> None:
        """Both tenants register the same device under its own ID."""
        for headers, title in ((self.alpha, "Alpha's lamp"), (self.beta, "Beta's lamp")):
            self._call("POST", "/api/things", headers, _td(LAMP, title, **parts), status=201)

    def _title(self, headers) -> str:
        return self._call("GET", f"/api/things/{LAMP}", headers)["title"]

    # -- catalog -----------------------------------------------------------------

    def test_each_tenant_has_its_own_thing(self) -> None:
        self._lamps()
        self.assertEqual(self._title(self.alpha), "Alpha's lamp")
        self.assertEqual(self._title(self.beta), "Beta's lamp")

        self._call("PUT", f"/api/things/{LAMP}", self.beta, _td(LAMP, "Renamed"))
        self.assertEqual(self._title(self.alpha), "Alpha's lamp")
        # Taken only within the own tenant.
        again = self._call("POST", "/api/things", self.alpha, _td(LAMP, "Again"), status=409)
        self.assertIn("already exists", again["detail"])

        self._call("DELETE", f"/api/things/{LAMP}", self.alpha)
        self._call("GET", f"/api/things/{LAMP}", self.alpha, status=404)
        self.assertEqual(self._title(self.beta), "Renamed")

    def test_shares_belong_to_one_of_them(self) -> None:
        self._lamps()
        everyone = {"shares": [{"user_id": None, "level": "view"}]}
        self._call("PUT", f"/api/thing-shares/{LAMP}", self.alpha, everyone)

        self.assertEqual(
            self._call("GET", f"/api/thing-shares/{LAMP}", self.beta),
            {"thing_id": LAMP, "shares": []},
        )
        self.assertEqual(self._title(self._key("alpha", ["things:read"])), "Alpha's lamp")
        self._call("GET", f"/api/things/{LAMP}", self._key("beta", ["things:read"]), status=404)

    def test_credentials_belong_to_one_of_them(self) -> None:
        self._lamps()
        path = f"/api/credentials/{LAMP}/token_sc"
        for headers, token in ((self.alpha, "alpha-token"), (self.beta, "beta-token")):
            body = {"scheme": "bearer", "credentials": {"token": token}}
            self._call("PUT", path, headers, body)

        def tokens() -> dict[str, list[str]]:
            secrets = self._call("GET", "/api/runtime/secrets", _RUNTIME)
            return {
                thing_id: [entry["credentials"]["token"] for entry in secret["entries"]]
                for thing_id, secret in secrets.items()
            }

        both = {
            _internal("alpha", LAMP): ["alpha-token"],
            _internal("beta", LAMP): ["beta-token"],
        }
        self.assertEqual(tokens(), both)
        # They go with their Thing only.
        self._call("DELETE", f"/api/things/{LAMP}", self.alpha)
        self.assertEqual(tokens(), {_internal("beta", LAMP): ["beta-token"]})

    def test_the_search_index_has_both(self) -> None:
        self._lamps()
        dimensions = get_settings().SEARCH_VECTOR_DIMENSIONS
        embeddings = AsyncMock()
        embeddings.aembed_documents.return_value = [[1.0] + [0.0] * (dimensions - 1)]
        store = SearchVectorStore(
            embeddings=embeddings, embedding_dimensions=dimensions, session_factory=self.sessions
        )

        async def run() -> None:
            for tenant_id in ("alpha", "beta"):
                with tenant_scope(tenant_id):
                    chunk = SearchIndexDocument(f"{tenant_id}'s lamp", {"id": LAMP})
                    await store.replace_thing_chunks(LAMP, [(LAMP, chunk)])
            with tenant_scope("alpha"):
                found = await store.get_device_chunk(LAMP)
                self.assertEqual(found.page_content, "alpha's lamp")
                await store.delete_thing_chunks(LAMP)
            with tenant_scope("beta"):
                found = await store.get_device_chunk(LAMP)
                self.assertEqual(found.page_content, "beta's lamp")

        asyncio.run(run())

    def test_the_knowledge_graph_has_both(self) -> None:
        self._lamps()
        title = "https://www.w3.org/2019/wot/td#title"
        query = f"SELECT ?name WHERE {{ GRAPH ?g {{ ?s <{title}> ?name }} }}"

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)

        async def names(store: RdfStoreService, tenant_id: str) -> list[str]:
            answer = await store.query(query=query, limit=9, thing_ids=[_internal(tenant_id, LAMP)])
            return [row["name"]["value"] for row in answer["rows"]]

        async def run() -> None:
            store = RdfStoreService(folder.name)
            await store.reindex(_load_all_things())
            self.assertEqual(await names(store, "alpha"), ["Alpha's lamp"])
            self.assertEqual(await names(store, "beta"), ["Beta's lamp"])
            await store.process_event({"eventType": "remove", "id": LAMP, "tenantId": "alpha"})
            self.assertEqual(await names(store, "alpha"), [])
            self.assertEqual(await names(store, "beta"), ["Beta's lamp"])

        asyncio.run(run())

    # -- the WoT runtime -----------------------------------------------------------

    def test_the_runtime_is_told_whose_thing_it_operates(self) -> None:
        self._lamps()
        sent: list[str] = []

        async def runtime(_client, _method, _path, payload=None, **_options):
            sent.append(payload["thing_id"])
            return {"result": {"success": True}}

        body = {"thing_id": LAMP, "property_name": "on"}
        with patch.object(WotRuntimeClient, "_request", runtime):
            for headers in (self.alpha, self.beta):
                self._call("POST", "/api/wot/runtime/read-property", headers, body)
        self.assertEqual(sent, [_internal("alpha", LAMP), _internal("beta", LAMP)])

    def test_the_runtime_gets_the_thing_it_asks_for(self) -> None:
        self._lamps()
        for tenant_id, title in (("alpha", "Alpha's lamp"), ("beta", "Beta's lamp")):
            internal = _internal(tenant_id, LAMP)
            # Nobody shared the lamps: the runtime works for everyone.
            thing = self._call("GET", f"/api/things/{internal}", _RUNTIME)
            self.assertEqual((thing["id"], thing["title"]), (internal, title))
            self.assertEqual(thing["document"]["id"], internal)
        listed = self._call("GET", "/api/things", _RUNTIME)["items"]
        self.assertEqual(
            [item["id"] for item in listed], [_internal("alpha", LAMP), _internal("beta", LAMP)]
        )

        # A plain ID could be anyone's, and a tenant that has no such Thing has none.
        self._call("GET", f"/api/things/{LAMP}", _RUNTIME, status=422)
        self._call("GET", f"/api/things/{_internal('default', LAMP)}", _RUNTIME, status=404)
        # It reads Things, and nothing more than before.
        self._call("DELETE", f"/api/things/{_internal('alpha', LAMP)}", _RUNTIME, status=403)

    def test_only_services_use_internal_ids(self) -> None:
        self._lamps()
        internal = _internal("beta", LAMP)
        for method in ("GET", "DELETE"):
            self._call(method, f"/api/things/{internal}", self.alpha, status=404)
        # For everyone else it is an ID like any other, and leads nowhere else.
        self._call("POST", "/api/things", self.alpha, _td(internal, "Odd"), status=201)
        self.assertEqual(self._title(self.beta), "Beta's lamp")
        nested = self._call("GET", f"/api/things/{_internal('alpha', internal)}", _RUNTIME)
        self.assertEqual(nested["title"], "Odd")

    def test_provider_actions_come_back_to_the_tenant_they_belong_to(self) -> None:
        def base(thing_id: str) -> str:
            encoded = base64.urlsafe_b64encode(thing_id.encode()).decode().rstrip("=")
            return f"wotbot+provider://runtime/things/{encoded}/actions/get"

        with self.sessions() as session, session.begin():
            for tenant_id in ("alpha", "beta"):
                actions = {"get": {"forms": [{"href": base(LAMP) + "{?page}"}, {"href": "x:y"}]}}
                with tenant_scope(tenant_id):
                    create_thing(session, _td(LAMP, tenant_id, actions=actions))
                    session.flush()
        seen: list[tuple[str, str]] = []

        async def invoke(_service, *, thing_id, **_options):
            seen.append((current_tenant_id(), thing_id))
            return {"kind": "response"}

        with patch("wotbot.discovery.routes.DiscoveryService.invoke_thing_action", invoke):
            for tenant_id in ("alpha", "beta"):
                internal = _internal(tenant_id, LAMP)
                thing = self._call("GET", f"/api/things/{internal}", _RUNTIME)
                forms = thing["document"]["actions"]["get"]["forms"]
                self.assertEqual(
                    [form["href"] for form in forms], [base(internal) + "{?page}", "x:y"]
                )
                body = {"thing_id": internal, "action": "get"}
                self._call("POST", "/api/discovery/runtime/invoke", _RUNTIME, body)
            body = {"thing_id": LAMP, "action": "get"}
            self._call("POST", "/api/discovery/runtime/invoke", _RUNTIME, body, status=422)
        self.assertEqual(seen, [("alpha", LAMP), ("beta", LAMP)])

    def test_people_never_see_internal_ids(self) -> None:
        self._lamps()
        internal = _internal("alpha", LAMP)
        answers = {
            "/runtime/read-property": (
                200,
                {"thing_id": internal, "result": {"payload": {"data": {"thing_id": internal}}}},
            ),
            "/runtime/subscribe-event": (
                200,
                {"subscription": {"subscriptionId": "s", "thingId": internal}, "created": True},
            ),
            "/runtime/invoke-action": (500, {"detail": f"Thing '{internal}' does not define 'x'"}),
        }

        class Response:
            def __init__(self, status: int, body: dict) -> None:
                self.status, self._body = status, body

            async def json(self, **_options):
                return self._body

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_error):
                return None

        def request(_session, _method, url, **_options):
            return Response(*answers[url.removeprefix(Settings().wot_runtime_url)])

        with patch("aiohttp.ClientSession.request", request):
            path = "/api/wot/runtime"
            read = self._call(
                "POST",
                f"{path}/read-property",
                self.alpha,
                {"thing_id": LAMP, "property_name": "on"},
            )
            handle = self._call(
                "POST",
                f"{path}/subscribe-event",
                self.alpha,
                {"thing_id": LAMP, "event_name": "on"},
            )
            failed = self._call(
                "POST",
                f"{path}/invoke-action",
                self.alpha,
                {"thing_id": LAMP, "action_name": "x"},
                status=502,
            )
        self.assertEqual(read["thing_id"], LAMP)
        # What a device answered is nobody's business here.
        self.assertEqual(read["result"]["payload"]["data"], {"thing_id": internal})
        self.assertEqual(handle["subscription"]["thingId"], LAMP)
        self.assertEqual(failed["detail"], f"Thing '{LAMP}' does not define 'x'")

        event = parse_runtime_stream_fields({"event_type": "event_received", "thing_id": internal})
        self.assertEqual(event["thing_id"], LAMP)

    # -- virtual Things --------------------------------------------------------------

    def _virtual_things(self) -> None:
        for headers, title in ((self.alpha, "Alpha"), (self.beta, "Beta")):
            body = {
                "id": VIRTUAL,
                "title": title,
                "td": {
                    "title": title,
                    "properties": {"level": {"type": "number", "readOnly": True}},
                    "actions": {"raise": {}},
                    "events": {"high": {"data": {"type": "number"}}},
                },
                "bindings": [
                    {
                        "affordance_type": "property",
                        "affordance_name": "level",
                        "kind": "computed",
                        "handler_code": f"def handle(input, state, context):\n    return '{title}'",
                        "cache_ttl_seconds": 60,
                    },
                    {
                        "affordance_type": "action",
                        "affordance_name": "raise",
                        "kind": "computed",
                        "handler_code": "def handle(input, state, context):\n    return None",
                    },
                    {
                        "affordance_type": "event",
                        "affordance_name": "high",
                        "kind": "emitted",
                        "handler_code": "def handle(input, state, context):\n    return None",
                        "trigger": {
                            "kind": "source_event",
                            "thing_id": LAMP,
                            "event_name": "switched",
                        },
                    },
                ],
                "status": "active",
            }
            with patch(
                "wotbot.virtual_things.routes.VirtualThingValidator.validate",
                AsyncMock(return_value={"ok": True}),
            ):
                self._call("PUT", f"/api/virtual-things/definitions/{VIRTUAL}", headers, body)

    def _definition(self, headers) -> dict[str, Any]:
        path = f"/api/virtual-things/definitions/{VIRTUAL}?include_disabled=true"
        return self._call("GET", path, headers)

    def _as_servient(self, method: str, tenant_id: str, path: str = "", body=None, status=200):
        url = f"/api/virtual-things/{_internal(tenant_id, VIRTUAL)}/{path}"
        return self._call(method, url, _SERVIENT, body, status=status)

    def test_each_tenant_has_its_own_virtual_thing(self) -> None:
        self._virtual_things()
        self._virtual_things()
        for headers, title in ((self.alpha, "Alpha"), (self.beta, "Beta")):
            definition = self._definition(headers)
            self.assertEqual((definition["title"], definition["version"]), (title, 2))
            self.assertEqual(len(definition["bindings"]), 3)

        self._call("DELETE", f"/api/virtual-things/definitions/{VIRTUAL}", self.alpha)
        self.assertEqual(len(self._definition(self.beta)["bindings"]), 3)

    def test_the_servient_serves_both(self) -> None:
        self._lamps()
        self._virtual_things()
        views = self._call("GET", "/api/virtual-things/servient/definitions", _SERVIENT)
        self.assertEqual(
            [(view["id"], view["td"]["id"], view["title"]) for view in views["definitions"]],
            [
                (_internal("alpha", VIRTUAL), _internal("alpha", VIRTUAL), "Alpha"),
                (_internal("beta", VIRTUAL), _internal("beta", VIRTUAL), "Beta"),
            ],
        )
        path = "/api/virtual-things/servient/definitions"
        view = self._call("GET", f"{path}/{_internal('beta', VIRTUAL)}", _SERVIENT)
        trigger = next(b["trigger"] for b in view["bindings"] if b["trigger"])
        # With this ID the servient finds the lamp of the same tenant.
        self.assertEqual(trigger["thing_id"], _internal("beta", LAMP))
        self._call("GET", f"{path}/{VIRTUAL}", _SERVIENT, status=422)
        # Only the servient can use these views.
        self._call("GET", path, self.alpha, status=403)

        # It registers what it serves in the tenant it belongs to, under its own ID.
        for tenant_id in ("alpha", "beta"):
            internal = _internal(tenant_id, VIRTUAL)
            self._call("PUT", f"/api/things/{internal}", _SERVIENT, _td(internal, tenant_id))
        for headers, title in ((self.alpha, "alpha"), (self.beta, "beta")):
            thing = self._call("GET", f"/api/things/{VIRTUAL}", headers)
            self.assertEqual((thing["title"], thing["document"]["id"]), (title, VIRTUAL))
        stray = _internal("alpha", "virtual:things:gone")
        self._call("PUT", f"/api/things/{stray}", _SERVIENT, _td(stray, "Gone"), status=422)
        self._call("POST", "/api/things", _SERVIENT, _td(stray, "Gone"), status=403)
        self._call("DELETE", f"/api/things/{_internal('alpha', VIRTUAL)}", _SERVIENT)
        self._call("GET", f"/api/things/{VIRTUAL}", self.alpha, status=404)
        self._call("GET", f"/api/things/{VIRTUAL}", self.beta)

    def test_handlers_run_for_the_right_virtual_thing(self) -> None:
        self._virtual_things()
        for tenant_id in ("alpha", "beta"):
            internal = _internal(tenant_id, VIRTUAL)
            self._call("PUT", f"/api/things/{internal}", _SERVIENT, _td(internal, tenant_id))
        ran: list[tuple[str, str, Any]] = []

        async def run_handler(_runner, binding, *, input_value, **_options):
            ran.append((binding.tenant_id, binding.thing_id, input_value))
            if binding.affordance_type == "property":
                return HandlerRunResult(binding.handler_code[-6:].strip("' "), {}, {})
            if binding.affordance_type == "action":
                return HandlerRunResult("ok", {}, {"raised_by": binding.tenant_id})
            return HandlerRunResult({"emit": True, "payload": 1, "state": {}}, {}, {})

        with patch.object(VirtualThingHandlerRunner, "run_handler", run_handler):
            # Cached for a minute, for each tenant on its own.
            for _ in range(2):
                alpha = self._as_servient("GET", "alpha", "properties/level")["value"]
                beta = self._as_servient("GET", "beta", "properties/level")["value"]
                self.assertEqual((alpha, beta), ("Alpha", "Beta"))
            self.assertEqual([tenant_id for tenant_id, *_ in ran], ["alpha", "beta"])

            self._as_servient("POST", "alpha", "actions/raise", {"input": None})
            self.assertEqual(self._definition(self.alpha)["shared_state"], {"raised_by": "alpha"})
            self.assertEqual(self._definition(self.beta)["shared_state"], {})

            ran.clear()
            source = {"trigger": "source_event", "source_thing_id": _internal("beta", LAMP)}
            self._as_servient("POST", "beta", "events/high/evaluate", {"input": source})
            # Handlers know the Thing that triggered them by its own ID.
            expected = {"trigger": "source_event", "source_thing_id": LAMP}
            self.assertEqual(ran, [("beta", VIRTUAL, expected)])

    def test_the_servient_is_told_whose_virtual_thing_changed(self) -> None:
        self._virtual_things()
        with tenant_scope("beta"):
            VirtualThingStore().enqueue_event_emission(
                thing_id=VIRTUAL, event_name="high", payload=1
            )
        with self.sessions() as session:
            events = session.scalars(
                select(ThingEventOutbox.payload_json).order_by(ThingEventOutbox.id)
            ).all()
        self.assertEqual(
            [(event["eventType"], event["id"], event["internalId"]) for event in events],
            [
                ("virtualThingDefinitionChanged", VIRTUAL, _internal("alpha", VIRTUAL)),
                ("virtualThingDefinitionChanged", VIRTUAL, _internal("beta", VIRTUAL)),
                ("virtualThingEventEmissionRequested", VIRTUAL, _internal("beta", VIRTUAL)),
            ],
        )

    def test_record_jobs_cannot_replace_or_clean_up_another_definition(self) -> None:
        self._virtual_things()
        store = VirtualRecordStore()
        job = CreateJobRequest(
            name="Levels",
            action={"kind": "prompt", "prompt": "Report the level"},
            trigger={"kind": "time", "schedule": {"kind": "interval", "interval_seconds": 60}},
        )
        with tenant_scope("alpha"):
            first, second = [
                asyncio.run(JobStore().create_job(job, next_run_at=None, subscription_id=None))
                for _ in range(2)
            ]
            records = "virtual:records:claimed"

            def claim(thing_id, owner):
                store.create_or_update_thing(
                    thing_id=thing_id,
                    source_job_id=owner,
                    schema_version=1,
                    record_schema={"type": "object", "properties": {"level": {"type": "number"}}},
                    title=owner,
                    description="",
                )

            async def compete():
                return await asyncio.gather(
                    asyncio.to_thread(claim, records, first.id),
                    asyncio.to_thread(claim, records, second.id),
                    return_exceptions=True,
                )

            outcomes = asyncio.run(compete())
            self.assertEqual(outcomes.count(None), 1, outcomes)
            if outcomes[0] is not None:
                first, second = second, first
            self.assertIsInstance(
                next(value for value in outcomes if value is not None), ValueError
            )
            # The winner may update its own schema.
            claim(records, first.id)
            for target in (records, VIRTUAL):
                original = VirtualThingStore().get_definition(target)
                with self.assertRaisesRegex(ValueError, "already in use"):
                    claim(target, second.id)
                store.delete_thing(target, source_job_id=second.id)
                self.assertEqual(VirtualThingStore().get_definition(target), original)
            self.assertTrue(store.thing_exists(records, source_job_id=first.id))
            self.assertFalse(store.thing_exists(VIRTUAL))
            with self.assertRaises(ValueError):
                store.submit_record(
                    thing_id=records,
                    source_job_id=second.id,
                    source_run_id="wrong",
                    data={"level": 1},
                )

    def test_records_of_the_same_thing_and_run_stay_apart(self) -> None:
        records = "virtual:records:shared"
        store = VirtualRecordStore()
        owners = {}
        job = CreateJobRequest(
            name="Levels",
            action={"kind": "prompt", "prompt": "Report the level"},
            trigger={"kind": "time", "schedule": {"kind": "interval", "interval_seconds": 60}},
        )
        for tenant_id, value in (("alpha", 1), ("beta", 2)):
            with tenant_scope(tenant_id):
                created = asyncio.run(
                    JobStore().create_job(job, next_run_at=None, subscription_id=None)
                )
                owners[tenant_id] = created.id
                store.create_or_update_thing(
                    thing_id=records,
                    source_job_id=created.id,
                    schema_version=1,
                    record_schema={"type": "object", "properties": {"level": {"type": "number"}}},
                    title=tenant_id,
                    description="",
                )
                store.submit_record(
                    thing_id=records,
                    source_job_id=created.id,
                    source_run_id="run-1",
                    data={"level": value},
                )
        for tenant_id, value in (("alpha", 1), ("beta", 2)):
            with tenant_scope(tenant_id):
                found = store.query_records(records, {})
                self.assertEqual([record["data"] for record in found], [{"level": value}])
        with tenant_scope("alpha"):
            store.delete_thing(records, source_job_id=owners["alpha"])
        with tenant_scope("beta"):
            self.assertEqual(len(store.query_records(records, {})), 1)
