"""Admins see every Thing; others only what is shared with them, enforced by Postgres."""

from __future__ import annotations

import asyncio
import json
import os
import unittest
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from tests.tenant_helpers import reset_tenants
from wotbot.api.wot_runtime import router as runtime_router
from wotbot.auth import actor as actor_module
from wotbot.auth.actor import OPERATOR, Actor, actor_scope
from wotbot.auth.run_tokens import RunTokens
from wotbot.catalog.router import router as catalog_router
from wotbot.catalog.sharing import (
    Share,
    ThingNotUsableError,
    ThingShare,
    replace_shares,
    require_usable_thing,
)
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
from wotbot.search.vector_store import SearchIndexDocument, SearchVectorStore
from wotbot.tenants import tenant_scope
from wotbot.tenants.store import create_tenant
from wotbot.tenants.visibility import ThingNotVisibleError, visible_thing_ids
from wotbot.users.store import create_session, create_user
from wotbot.virtual_things.routes import router as virtual_things_router

pytestmark = pytest.mark.skipif(
    not os.getenv("WOTBOT_TEST_DATABASE_URL"),
    reason="WOTBOT_TEST_DATABASE_URL is required for Postgres sharing tests",
)

LAMP, HEATER, SAFE = "urn:alpha:lamp", "urn:alpha:heater", "urn:alpha:safe"
_THING_IDS = text("SELECT id FROM things ORDER BY id")
_OK = {"ok": True, "result": {"payload": {"kind": "inline", "data": 1}}}


def _close_cached_handles() -> None:
    if get_connection_pool.cache_info().currsize:
        get_connection_pool().close()
    get_connection_pool.cache_clear()
    get_session_factory.cache_clear()
    if get_sqlalchemy_engine.cache_info().currsize:
        get_sqlalchemy_engine().dispose()
    get_sqlalchemy_engine.cache_clear()


def _reset() -> None:
    with get_connection_pool().connection() as connection:
        reset_tenants(connection)
        connection.commit()


def _td(thing_id: str) -> dict:
    return {
        "@context": "https://www.w3.org/2022/wot/td/v1.1",
        "id": thing_id,
        "title": thing_id.rsplit(":", 1)[-1],
        "securityDefinitions": {"nosec_sc": {"scheme": "nosec"}},
        "security": "nosec_sc",
    }


class _HashEmbeddings:
    def __init__(self, dimensions: int) -> None:
        self.dimensions = dimensions

    def _vector(self, _text: str) -> list[float]:
        return [1.0] + [0.0] * (self.dimensions - 1)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    def embed_query(self, text_: str) -> list[float]:
        return self._vector(text_)

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.embed_documents(texts)

    async def aembed_query(self, text_: str) -> list[float]:
        return self.embed_query(text_)


class SharedThings(unittest.TestCase):
    """In tenant alpha: the lamp is shared with everyone to view, the heater with
    Mia to use, and the safe with nobody. Beta has a Thing of its own."""

    def setUp(self) -> None:
        self._saved_url = os.environ.get("REGISTRY_DATABASE_URL")
        os.environ["REGISTRY_DATABASE_URL"] = os.environ["WOTBOT_TEST_DATABASE_URL"]
        get_settings.cache_clear()
        _close_cached_handles()
        init_db()
        _reset()
        self.sessions = get_session_factory()
        with self.sessions() as session:
            for tenant_id in ("alpha", "beta"):
                create_tenant(session, tenant_id=tenant_id, title=tenant_id.title())
            session.commit()
        with tenant_scope("alpha"), self.sessions() as session:
            ids = {
                name: create_user(session, email=f"{name}@example.org", role=role).id
                for name, role in (("ada", "admin"), ("mia", "member"), ("max", "member"))
            }
            for thing_id in (LAMP, HEATER, SAFE):
                create_thing(session, _td(thing_id))
            replace_shares(session, LAMP, [Share(None, "view")], created_by=ids["ada"])
            replace_shares(session, HEATER, [Share(ids["mia"], "use")], created_by=ids["ada"])
            session.commit()
        with tenant_scope("beta"), self.sessions() as session:
            create_thing(session, _td("urn:beta:lamp"))
            beta_user = create_user(session, email="bea@example.org", role="member").id
            session.commit()
        self.beta_user = beta_user
        self.ids = ids
        self.ada = Actor(scopes=frozenset(ROLE_SCOPES["admin"]), user_id=ids["ada"])
        self.mia = Actor(scopes=frozenset(ROLE_SCOPES["member"]), user_id=ids["mia"])
        self.max = Actor(scopes=frozenset(ROLE_SCOPES["member"]), user_id=ids["max"])
        self.tokens = RunTokens(self.sessions)
        app = FastAPI()
        app.include_router(catalog_router)
        app.include_router(runtime_router)
        app.include_router(virtual_things_router)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        _reset()
        _close_cached_handles()
        if self._saved_url is None:
            os.environ.pop("REGISTRY_DATABASE_URL", None)
        else:
            os.environ["REGISTRY_DATABASE_URL"] = self._saved_url
        get_settings.cache_clear()

    def _seen_by(self, actor: Actor | None) -> list[str]:
        with (
            tenant_scope("alpha"),
            actor_scope(actor) if actor else _nothing(),
            self.sessions() as session,
        ):
            return session.scalars(_THING_IDS).all()

    def _signed_in(self, actor: Actor) -> dict[str, str]:
        """A sign-in session of the actor's user (run tokens only reach device routes)."""
        with tenant_scope("alpha"), self.sessions() as session:
            token, _ = create_session(session, actor.user_id, ttl=timedelta(minutes=5))
            session.commit()
        return {"Authorization": f"Bearer {token}"}

    def _token(self, actor: Actor) -> dict[str, str]:
        token = self.tokens.issue(actor, "alpha", ttl=timedelta(minutes=5))
        return {"Authorization": f"Bearer {token}"}


class ThingSharingTestCase(SharedThings):
    def test_members_see_only_things_shared_with_them_or_everyone(self) -> None:
        self.assertEqual(self._seen_by(self.ada), [HEATER, LAMP, SAFE])
        self.assertEqual(self._seen_by(self.mia), [HEATER, LAMP])
        self.assertEqual(self._seen_by(self.max), [LAMP])
        with tenant_scope("alpha"), actor_scope(self.max):
            self.assertEqual(visible_thing_ids(), [LAMP])

    def test_without_an_actor_only_things_shared_with_everyone_are_seen(self) -> None:
        with patch.object(actor_module, "_unbound", None):
            self.assertEqual(self._seen_by(None), [LAMP])

    def test_new_things_are_seen_only_by_admins_until_shared(self) -> None:
        with tenant_scope("alpha"), actor_scope(self.ada), self.sessions() as session:
            create_thing(session, _td("urn:alpha:new"))
            session.commit()
        self.assertNotIn("urn:alpha:new", self._seen_by(self.mia))
        self.assertIn("urn:alpha:new", self._seen_by(self.ada))

    def test_members_cannot_change_things_or_shares_even_with_raw_sql(self) -> None:
        with tenant_scope("alpha"), actor_scope(self.mia), self.sessions() as session:
            # The heater is shared with Mia, so she sees what she cannot change.
            changed = session.execute(
                text(f"UPDATE things SET title = 'mine' WHERE id = '{HEATER}'")
            ).rowcount
            changed += session.execute(text("UPDATE thing_shares SET level = 'use'")).rowcount
            self.assertEqual(changed, 0)
            with self.assertRaisesRegex(DBAPIError, "row-level security"):
                session.execute(
                    text(
                        "INSERT INTO thing_shares (tenant_id, thing_id, user_id, level) "
                        f"VALUES ('alpha', '{SAFE}', '{self.ids['mia']}', 'use')"
                    )
                )
            session.rollback()
            removed = session.execute(text("DELETE FROM things")).rowcount
            removed += session.execute(text("DELETE FROM thing_shares")).rowcount
            session.commit()
        self.assertEqual(removed, 0)
        self.assertEqual(self._seen_by(self.ada), [HEATER, LAMP, SAFE])

    def test_members_see_only_their_own_and_tenant_wide_shares(self) -> None:
        with tenant_scope("alpha"), actor_scope(self.max), self.sessions() as session:
            seen = session.execute(text("SELECT thing_id FROM thing_shares")).scalars().all()
        self.assertEqual(seen, [LAMP])  # not that Mia may use the heater

    def test_search_and_credentials_follow_sharing(self) -> None:
        dimensions = get_settings().SEARCH_VECTOR_DIMENSIONS
        store = SearchVectorStore(
            embeddings=_HashEmbeddings(dimensions),
            embedding_dimensions=dimensions,
            session_factory=self.sessions,
        )

        async def run(actor, operation):
            with tenant_scope("alpha"), actor_scope(actor):
                return await operation()

        for thing_id in (LAMP, HEATER, SAFE):
            asyncio.run(
                run(
                    OPERATOR,
                    lambda thing_id=thing_id: store.replace_thing_chunks(
                        thing_id,
                        [(f"{thing_id}#0", SearchIndexDocument(thing_id, {"id": thing_id}))],
                    ),
                )
            )
        found = asyncio.run(run(self.max, lambda: store.query_similar("device", limit=10)))
        self.assertEqual([match.metadata["id"] for match in found], [LAMP])
        found = asyncio.run(run(self.ada, lambda: store.query_similar("device", limit=10)))
        self.assertEqual(len(found), 3)

        with tenant_scope("alpha"), actor_scope(self.ada), self.sessions() as session:
            session.execute(
                text(
                    "INSERT INTO thing_credentials (id, thing_id, security_name, scheme, "
                    f"credentials, tenant_id) VALUES ('c1', '{HEATER}', 'basic_sc', 'basic', "
                    "'{}', 'alpha')"
                )
            )
            session.commit()
        for actor, expected in ((self.mia, 0), (self.ada, 1)):
            with tenant_scope("alpha"), actor_scope(actor), self.sessions() as session:
                count = session.execute(text("SELECT count(*) FROM thing_credentials")).scalar()
            self.assertEqual(count, expected)

    def test_using_a_thing_needs_a_use_share(self) -> None:
        with tenant_scope("alpha"), actor_scope(self.mia):
            require_usable_thing(HEATER)
            with self.assertRaises(ThingNotUsableError):
                require_usable_thing(LAMP)
            with self.assertRaises(ThingNotVisibleError):
                require_usable_thing(SAFE)
        with tenant_scope("alpha"), actor_scope(self.ada):
            require_usable_thing(SAFE)

    def test_device_calls_follow_the_shares(self) -> None:
        toggle = {"action_name": "toggle"}
        read = {"property_name": "on"}
        mia, max_ = self._token(self.mia), self._token(self.max)
        # A key of Mia's that may only read Things.
        reader = self._token(Actor(scopes=frozenset({"things:read"}), user_id=self.mia.user_id))
        with patch.object(WotRuntimeClient, "_request", AsyncMock(return_value=_OK)) as runtime:
            post = self.client.post
            calls = {
                "mia invokes the heater": post(
                    "/api/wot/runtime/invoke-action",
                    headers=mia,
                    json={"thing_id": HEATER, **toggle},
                ),
                "mia invokes the lamp": post(
                    "/api/wot/runtime/invoke-action", headers=mia, json={"thing_id": LAMP, **toggle}
                ),
                "mia reads the lamp": post(
                    "/api/wot/runtime/read-property", headers=mia, json={"thing_id": LAMP, **read}
                ),
                "max reads the heater": post(
                    "/api/wot/runtime/read-property",
                    headers=max_,
                    json={"thing_id": HEATER, **read},
                ),
                "mia's read-only key invokes the heater": post(
                    "/api/wot/runtime/invoke-action",
                    headers=reader,
                    json={"thing_id": HEATER, **toggle},
                ),
                "mia writes the safe": post(
                    "/api/wot/runtime/write-property",
                    headers=mia,
                    json={"thing_id": SAFE, "value": 1, **read},
                ),
            }
        self.assertEqual(
            {name: response.status_code for name, response in calls.items()},
            {
                "mia invokes the heater": 200,
                "mia invokes the lamp": 403,
                "mia reads the lamp": 200,
                "max reads the heater": 404,
                "mia's read-only key invokes the heater": 403,
                "mia writes the safe": 404,
            },
        )
        self.assertIn("to view, not to use", calls["mia invokes the lamp"].json()["detail"])
        self.assertEqual(runtime.await_count, 2)

    def test_virtual_thing_routes_follow_the_shares(self) -> None:
        mia, ada = self._signed_in(self.mia), self._signed_in(self.ada)
        get = self.client.get
        # Definitions carry handler code and config: only for those who manage Things.
        self.assertEqual(get("/api/virtual-things/definitions", headers=mia).status_code, 403)
        self.assertEqual(
            get(f"/api/virtual-things/servient/definitions/{SAFE}", headers=mia).status_code, 403
        )
        self.assertEqual(get("/api/virtual-things/definitions", headers=ada).status_code, 200)
        with patch(
            "wotbot.virtual_things.routes.VirtualThingDispatcher.read_property",
            AsyncMock(return_value=21),
        ) as dispatched:
            unshared = get(f"/api/virtual-things/{SAFE}/properties/on", headers=mia)
            shared = get(f"/api/virtual-things/{LAMP}/properties/on", headers=mia)
        self.assertEqual((unshared.status_code, shared.status_code), (404, 200), unshared.text)
        self.assertEqual(dispatched.await_count, 1)

    def test_share_replacement_locks_the_parent_even_when_initially_empty(self) -> None:
        with tenant_scope("alpha"), self.sessions() as first, self.sessions() as second:
            replace_shares(first, SAFE, [Share(self.mia.user_id, "view")], created_by=None)
            second.execute(text("SET LOCAL lock_timeout = '250ms'"))
            with self.assertRaises(DBAPIError) as blocked:
                replace_shares(second, SAFE, [Share(self.max.user_id, "use")], created_by=None)
            self.assertEqual(blocked.exception.orig.sqlstate, "55P03")
            second.rollback()
            first.commit()
            rows = replace_shares(second, SAFE, [Share(self.max.user_id, "use")], created_by=None)
            self.assertEqual([row.user_id for row in rows], [self.max.user_id])

    def test_thing_url_ending_in_shares_still_round_trips(self) -> None:
        from urllib.parse import quote

        ada = self._signed_in(self.ada)
        thing_id = "https://example.org/devices/shares"
        path = "/api/things/" + quote(thing_id, safe="")
        response = self.client.post("/api/things", headers=ada, json=_td(thing_id))
        self.assertEqual(response.status_code, 201, response.text)
        updated = self.client.put(path, headers=ada, json={**_td(thing_id), "title": "Changed"})
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(self.client.get(path, headers=ada).json()["document"]["title"], "Changed")
        shares = self.client.get("/api/thing-shares/" + quote(thing_id, safe=""), headers=ada)
        self.assertEqual(shares.json()["shares"], [])

    def test_stream_filters_revoked_targets_in_flight_and_on_reconnect(self) -> None:
        headers = self._signed_in(self.mia)
        fake = AsyncMock()
        reads = 0

        async def read(*args, **kwargs):
            nonlocal reads
            reads += 1
            self.assertLessEqual(reads, 2)
            if reads == 1:
                with tenant_scope("alpha"), actor_scope(self.ada), self.sessions.begin() as session:
                    replace_shares(session, LAMP, [], created_by=None)
            else:
                with tenant_scope("alpha"), actor_scope(self.ada), self.sessions.begin() as session:
                    replace_shares(session, HEATER, [], created_by=None)
            return [
                (
                    "stream",
                    [
                        (
                            f"{reads}-{i}",
                            {
                                "thing_id": thing,
                                "subscription_id": thing,
                                "event_type": "event_received",
                                "payload_base64": "MQ==",
                            },
                        )
                        for i, thing in enumerate((LAMP, HEATER))
                    ],
                )
            ]

        async def status(_, identifier):
            return {
                "exists": True,
                "thingId": identifier,
                "namespace": f"user:alpha:{self.mia.user_id}",
            }

        fake.xread.side_effect = read
        fake.xrevrange.return_value = []
        with (
            patch.object(WotRuntimeClient, "subscription_status", status),
            patch.object(
                WotRuntimeClient, "renew_subscription", AsyncMock(return_value={"renewed": True})
            ),
            patch("wotbot.api.wot_runtime.redis.from_url", return_value=fake),
        ):
            path = f"/api/wot/runtime/events?subscriptions={LAMP},{HEATER}"

            def delivered() -> list[str]:
                # Ended ones are named again, but only by the ID the client sent.
                lines = self.client.get(path, headers=headers).text.split("\n\n")
                return [
                    json.loads(line.removeprefix("data: "))["thingId"]
                    for line in lines
                    if line.startswith("data: ")
                ]

            self.assertEqual(delivered(), [HEATER])
            self.assertEqual(delivered(), [])
            self.assertEqual(reads, 2)

    def test_admins_share_things_through_the_api(self) -> None:
        ada, max_ = self._signed_in(self.ada), self._signed_in(self.max)
        url = f"/api/thing-shares/{SAFE}"
        body = {"shares": [{"user_id": self.ids["max"], "level": "use"}, {"level": "view"}]}

        self.assertEqual(self.client.put(url, headers=max_, json=body).status_code, 403)
        response = self.client.put(url, headers=ada, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            {(share["user_id"], share["level"]) for share in response.json()["shares"]},
            {(None, "view"), (self.ids["max"], "use")},
        )
        self.assertEqual(
            self.client.get(url, headers=ada).json()["shares"], response.json()["shares"]
        )
        self.assertIn(SAFE, self._seen_by(self.mia))
        with tenant_scope("alpha"), actor_scope(self.max):
            require_usable_thing(SAFE)

        refused = {
            "a user of another tenant": {"shares": [{"user_id": self.beta_user, "level": "view"}]},
            "nobody known": {"shares": [{"user_id": "u-nobody", "level": "view"}]},
            "everyone twice": {"shares": [{"level": "view"}, {"level": "use"}]},
            "a made-up level": {"shares": [{"level": "own"}]},
        }
        for case, refused_body in refused.items():
            with self.subTest(case):
                self.assertEqual(
                    self.client.put(url, headers=ada, json=refused_body).status_code, 422
                )
        self.assertEqual(
            self.client.get("/api/thing-shares/urn:beta:lamp", headers=ada).status_code, 404
        )

        # An empty list takes the Thing back from everyone.
        self.assertEqual(self.client.put(url, headers=ada, json={"shares": []}).status_code, 200)
        self.assertNotIn(SAFE, self._seen_by(self.mia))

    def test_listings_say_what_the_caller_may_do(self) -> None:
        def listed(actor: Actor) -> dict[str, dict]:
            response = self.client.get("/api/things", headers=self._signed_in(actor))
            self.assertEqual(response.status_code, 200, response.text)
            return {item["id"]: item for item in response.json()["items"]}

        mia = listed(self.mia)
        self.assertEqual({k: v["access"] for k, v in mia.items()}, {LAMP: "view", HEATER: "use"})
        self.assertNotIn("sharing", mia[LAMP])  # members don't learn who else has access

        ada = listed(self.ada)
        self.assertEqual(
            {k: (v["access"], v["sharing"]) for k, v in ada.items()},
            {
                LAMP: ("manage", {"everyone": "view", "groups": 0, "people": 0}),
                HEATER: ("manage", {"everyone": None, "groups": 0, "people": 1}),
                SAFE: ("manage", {"everyone": None, "groups": 0, "people": 0}),
            },
        )
        detail = self.client.get(f"/api/things/{HEATER}", headers=self._signed_in(self.mia)).json()
        self.assertEqual(detail["access"], "use")

    def test_shares_go_with_their_thing_or_user(self) -> None:
        with tenant_scope("alpha"), actor_scope(self.ada), self.sessions() as session:
            session.execute(text(f"DELETE FROM users WHERE id = '{self.ids['mia']}'"))
            session.execute(text(f"DELETE FROM things WHERE id = '{LAMP}'"))
            session.commit()
            self.assertEqual(session.scalars(select(ThingShare.thing_id)).all(), [])


class _nothing:
    def __enter__(self):
        return None

    def __exit__(self, *_exc):
        return False
