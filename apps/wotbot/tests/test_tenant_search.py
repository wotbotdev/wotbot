"""Tenant isolation of the semantic search index on Postgres."""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import random
import unittest

import pytest
from langchain_core.embeddings import Embeddings
from sqlalchemy import select

from tests.tenant_helpers import reset_tenants
from wotbot.auth.actor import Actor, actor_scope
from wotbot.catalog.store import create_thing
from wotbot.core.config import get_settings
from wotbot.core.database import (
    get_connection_pool,
    get_session_factory,
    get_sqlalchemy_engine,
    init_db,
)
from wotbot.core.scopes import ROLE_SCOPES
from wotbot.rdf.api import _load_all_things
from wotbot.search.models import SearchIndexChunk
from wotbot.search.vector_store import SearchIndexDocument, SearchVectorStore
from wotbot.tenants import all_tenants_scope, tenant_scope

pytestmark = pytest.mark.skipif(
    not os.getenv("WOTBOT_TEST_DATABASE_URL"),
    reason="WOTBOT_TEST_DATABASE_URL is required for Postgres tenant tests",
)


class _HashEmbeddings(Embeddings):
    """Deterministic, offline embeddings: one hot dimension per text hash."""

    def __init__(self, dimensions: int) -> None:
        self.dimensions = dimensions

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        vector[int(hashlib.sha256(text.encode()).hexdigest(), 16) % self.dimensions] = 1.0
        return vector

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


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


class TenantSearchTestCase(unittest.TestCase):
    def setUp(self) -> None:
        names = ("REGISTRY_DATABASE_URL",)
        self._saved_env = {name: os.environ.get(name) for name in names}
        os.environ["REGISTRY_DATABASE_URL"] = os.environ["WOTBOT_TEST_DATABASE_URL"]
        get_settings.cache_clear()
        _close_cached_handles()
        init_db()
        with get_connection_pool().connection() as connection:
            reset_tenants(connection)
            connection.commit()
        self.sessions = get_session_factory()
        from wotbot.tenants.store import create_tenant

        with self.sessions() as session, session.begin():
            for tenant_id in ("alpha", "beta"):
                create_tenant(session, tenant_id=tenant_id, title=tenant_id)
        self.dimensions = get_settings().search_vector_dimensions
        self.store = SearchVectorStore(
            embeddings=_HashEmbeddings(self.dimensions),
            embedding_dimensions=self.dimensions,
            session_factory=self.sessions,
        )

    def tearDown(self) -> None:
        _close_cached_handles()
        for name, value in self._saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        get_settings.cache_clear()

    def _index(self, tenant_id: str, thing_id: str) -> None:
        async def index() -> None:
            with tenant_scope(tenant_id):
                await self.store.replace_thing_chunks(
                    thing_id,
                    [(f"{thing_id}#0", SearchIndexDocument(f"{thing_id} lamp", {"id": thing_id}))],
                )

        asyncio.run(index())

    def _in(self, tenant_id: str, coroutine_factory):
        async def run():
            with tenant_scope(tenant_id):
                return await coroutine_factory()

        return asyncio.run(run())

    def test_search_only_returns_the_active_tenant(self) -> None:
        for tenant_id in ("default", "alpha", "beta"):
            self._index(tenant_id, f"urn:test:{tenant_id}-lamp")

        matches = self._in("alpha", lambda: self.store.query_similar("lamp", limit=10))
        self.assertEqual([match.metadata["id"] for match in matches], ["urn:test:alpha-lamp"])

        chunk = self._in("alpha", lambda: self.store.get_device_chunk("urn:test:beta-lamp"))
        self.assertIsNone(chunk)

    def _fill(self, tenant_id: str, name: str, count: int, *, spread: float) -> list[str]:
        """Index ``count`` Things around "lamp"; their IDs, nearest first."""
        target = _HashEmbeddings(self.dimensions).embed_query("lamp")
        noise = random.Random(name)
        scale = spread / math.sqrt(self.dimensions)
        by_distance = []
        with get_connection_pool().connection() as connection, connection.cursor() as cursor:
            for index in range(count):
                thing_id = f"urn:test:{tenant_id}-{name}-{index}"
                vector = [value + scale * noise.gauss(0, 1) for value in target]
                cursor.execute(
                    "INSERT INTO things (id, tenant_id, title, description, document, "
                    "document_hash) VALUES (%s, %s, %s, '', '{}', 'hash')",
                    (thing_id, tenant_id, thing_id),
                )
                cursor.execute(
                    "INSERT INTO search_index_chunks (chunk_id, thing_id, tenant_id, "
                    "page_content, metadata_json, embedding) "
                    "VALUES (%s, %s, %s, 'a lamp', jsonb_build_object('id', %s::text), %s::vector)",
                    (f"{thing_id}#0", thing_id, tenant_id, thing_id, str(vector)),
                )
                similarity = math.sumprod(vector, target) / math.hypot(*vector)
                by_distance.append((-similarity, thing_id))
            connection.commit()
        return [thing_id for _, thing_id in sorted(by_distance)]

    def _found(self, tenant_id: str, limit: int) -> list[str]:
        # Let Postgres plan as on a database that has been in use.
        with get_connection_pool().connection() as connection:
            connection.execute("ANALYZE things, search_index_chunks, thing_shares")
        matches = self._in(tenant_id, lambda: self.store.query_similar("lamp", limit=limit))
        return [match.metadata["id"] for match in matches]

    def test_nearer_things_of_another_tenant_do_not_hide_a_tenants_own(self) -> None:
        self._fill("alpha", "lamp", 300, spread=0.2)
        own = self._fill("beta", "lantern", 300, spread=1.0)
        self.assertEqual(self._found("beta", 5), own[:5])
        self.assertEqual(self._found("beta", 60), own[:60])

    def test_nearer_things_a_member_may_not_see_do_not_hide_shared_ones(self) -> None:
        self._fill("alpha", "lamp", 300, spread=0.2)
        shared = self._fill("alpha", "lantern", 3, spread=1.0)
        with get_connection_pool().connection() as connection:
            for thing_id in shared:
                connection.execute(
                    "INSERT INTO thing_shares (thing_id, tenant_id, user_id, level) "
                    "VALUES (%s, 'alpha', NULL, 'view')",
                    (thing_id,),
                )
            connection.commit()
        with actor_scope(Actor(scopes=frozenset(ROLE_SCOPES["member"]), user_id="mia")):
            self.assertEqual(self._found("alpha", 5), shared)

    def test_deleting_from_another_tenant_leaves_the_chunk(self) -> None:
        self._index("beta", "urn:test:beta-lamp")
        self._in("alpha", lambda: self.store.delete_thing_chunks("urn:test:beta-lamp"))
        chunk = self._in("beta", lambda: self.store.get_device_chunk("urn:test:beta-lamp"))
        self.assertIsNotNone(chunk)

    def test_reindexing_in_the_same_tenant_replaces_the_chunk(self) -> None:
        self._index("alpha", "urn:test:alpha-lamp")
        self._index("alpha", "urn:test:alpha-lamp")
        with all_tenants_scope(), self.sessions() as session:
            rows = session.scalars(select(SearchIndexChunk)).all()
            self.assertEqual(
                [(row.thing_id, row.tenant_id) for row in rows],
                [("urn:test:alpha-lamp", "alpha")],
            )

    def test_rdf_reindex_still_loads_every_tenant(self) -> None:
        for tenant_id in ("default", "alpha"):
            with tenant_scope(tenant_id), self.sessions() as session:
                create_thing(session, _td(f"urn:test:{tenant_id}-lamp"))
                session.commit()

        thing_ids = sorted(thing_id for thing_id, _ in _load_all_things())
        self.assertEqual(
            thing_ids,
            [
                "urn:wotbot:thing:alpha:urn:test:alpha-lamp",
                "urn:wotbot:thing:default:urn:test:default-lamp",
            ],
        )

    def _create_things(self, *tenant_ids: str) -> None:
        for tenant_id in tenant_ids:
            with tenant_scope(tenant_id), self.sessions() as session:
                create_thing(session, _td(f"urn:test:{tenant_id}-lamp"))
                session.commit()

    def test_sparql_requests_name_only_the_active_tenant_things(self) -> None:
        from wotbot.clients.rdf_service import RdfServiceClient
        from wotbot.tenants import all_tenants_scope
        from wotbot.tenants.visibility import visible_thing_ids

        self._create_things("default", "alpha", "beta")
        with tenant_scope("alpha"):
            self.assertEqual(visible_thing_ids(), ["urn:test:alpha-lamp"])
        with tenant_scope("gamma"):
            self.assertEqual(visible_thing_ids(), [])
        with all_tenants_scope():
            self.assertIsNone(visible_thing_ids())

        client = RdfServiceClient(get_settings())
        sent: list[dict] = []

        async def capture(method, path, payload=None):
            sent.append(payload)
            return {"type": "select", "rows": []}

        client._request = capture  # type: ignore[method-assign]
        self._in("beta", lambda: client.query(query="SELECT * WHERE { ?s ?p ?o }", limit=5))
        self.assertEqual(sent[0]["thing_ids"], ["urn:wotbot:thing:beta:urn:test:beta-lamp"])
