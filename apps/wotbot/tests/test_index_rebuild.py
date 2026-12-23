"""Rebuilding a tenant's search index around Things and outages that fail it."""

from __future__ import annotations

import asyncio
import os
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy import select, update

from tests.tenant_helpers import reset_tenants
from wotbot.auth.actor import OPERATOR, actor_scope
from wotbot.catalog.store import create_thing, delete_thing
from wotbot.core.config import get_settings
from wotbot.core.database import (
    get_connection_pool,
    get_session_factory,
    get_sqlalchemy_engine,
    init_db,
)
from wotbot.search.embeddings import OpenAIEmbeddingsAdapter
from wotbot.search.models import SearchIndexChunk
from wotbot.search.service import ThingSearchService
from wotbot.tenants import tenant_scope
from wotbot.tenants.models import Tenant
from wotbot.tenants.policy import activate
from wotbot.tenants.store import create_tenant, update_tenant
from wotbot.thing_indexer import profiles
from wotbot.thing_indexer.profiles import TenantIndexer

pytestmark = pytest.mark.skipif(
    not os.getenv("WOTBOT_TEST_DATABASE_URL"),
    reason="WOTBOT_TEST_DATABASE_URL is required for Postgres index tests",
)


def _close_cached_handles() -> None:
    if get_connection_pool.cache_info().currsize:
        get_connection_pool().close()
    get_connection_pool.cache_clear()
    get_session_factory.cache_clear()
    if get_sqlalchemy_engine.cache_info().currsize:
        get_sqlalchemy_engine().dispose()
    get_sqlalchemy_engine.cache_clear()


class _Index:
    """Tenant ``alpha``, its indexer, and a model that refuses what ``bad`` names."""

    def __init__(self) -> None:
        self.settings = get_settings().model_copy(
            update={"openai_api_key": "key", "openai_embedding_api_key": "key"}
        )
        self.sessions = get_session_factory()
        self.indexer = TenantIndexer(self.settings)
        self.search = ThingSearchService(self.settings)
        self.bad: set[str] = set()
        self.down = False
        self.summarized: list[str] = []
        self.now = 1000.0

    async def summarize(self, _client, *, model, thing_td):
        self.summarized.append(thing_td["title"])
        return thing_td["title"]

    async def embed(self, _adapter, texts):
        if self.down or any(name in text for name in self.bad for text in texts):
            raise RuntimeError("input is too large")
        return [[1.0] * self.settings.search_vector_dimensions for _ in texts]

    async def embed_query(self, _adapter, _text):
        return [1.0] * self.settings.search_vector_dimensions

    def add(self, *names: str) -> None:
        with tenant_scope("alpha"), self.sessions() as session:
            for name in names:
                create_thing(
                    session,
                    {
                        "@context": "https://www.w3.org/2022/wot/td/v1.1",
                        "id": f"urn:test:{name}",
                        "title": name,
                        "securityDefinitions": {"nosec_sc": {"scheme": "nosec"}},
                        "security": "nosec_sc",
                    },
                )
            session.commit()

    def status(self, value: str | None = None) -> str:
        with self.sessions() as session:
            if value:
                session.execute(
                    update(Tenant).where(Tenant.id == "alpha").values(index_status=value)
                )
                session.commit()
            return session.scalar(select(Tenant.index_status).where(Tenant.id == "alpha"))

    def rebuild(self, *, after: float = 0.0) -> list[str]:
        """Reconcile once, ``after`` seconds later; the Things summarized for it."""
        self.now += after
        self.summarized.clear()
        asyncio.run(self.indexer.reconcile())
        return sorted(self.summarized)

    def found(self) -> list[str]:
        async def query():
            with tenant_scope("alpha"), actor_scope(OPERATOR):
                await activate()
                return await self.search.search("anything", k=50)

        return sorted(item["title"] for item in asyncio.run(query()))


@pytest.fixture
def index(monkeypatch):
    monkeypatch.setenv("REGISTRY_DATABASE_URL", os.environ["WOTBOT_TEST_DATABASE_URL"])
    get_settings.cache_clear()
    _close_cached_handles()
    init_db()
    with get_connection_pool().connection() as connection:
        reset_tenants(connection)
        connection.commit()
    with get_session_factory()() as session:
        create_tenant(session, tenant_id="alpha", title="Alpha")
        session.commit()
    index = _Index()
    with (
        patch("wotbot.thing_indexer.service.generate_summary", index.summarize),
        patch.object(OpenAIEmbeddingsAdapter, "aembed_documents", lambda *a: index.embed(*a)),
        patch.object(OpenAIEmbeddingsAdapter, "aembed_query", lambda *a: index.embed_query(*a)),
        patch.object(profiles.time, "monotonic", lambda: index.now),
    ):
        yield index
    _close_cached_handles()
    get_settings.cache_clear()


def test_one_thing_that_cannot_be_embedded_does_not_take_search_down(index):
    index.add("lamp", "monster", "switch")
    index.bad = {"monster"}
    index.status("pending")
    with pytest.raises(HTTPException) as error:
        index.found()
    assert error.value.status_code == 503

    assert index.rebuild() == ["lamp", "monster", "switch"]
    assert index.status() == "partial"
    assert index.found() == ["lamp", "switch"]

    # No more model calls until a retry is due, and then only for that Thing.
    for _ in range(3):
        assert index.rebuild(after=15) == []
    assert index.rebuild(after=60) == ["monster"]
    assert index.status() == "partial"
    assert index.found() == ["lamp", "switch"]
    # Each retry comes later than the last.
    assert index.rebuild(after=60) == []
    assert index.rebuild(after=60) == ["monster"]
    assert index.rebuild(after=24 * 60 * 60) == ["monster"]

    index.bad.clear()
    assert index.rebuild(after=24 * 60 * 60) == ["monster"]
    assert index.status() == "ready"
    assert index.found() == ["lamp", "monster", "switch"]
    assert index.rebuild(after=24 * 60 * 60) == []


def test_an_outage_stops_the_rebuild_which_then_continues_where_it_was(index):
    names = [f"thing-{number:02}" for number in range(12)]
    index.add(*names)
    index.status("pending")
    done = []
    original = index.embed

    async def embed(adapter, texts):
        index.down = index.down or len(done) >= 3
        result = await original(adapter, texts)
        done.append(texts)
        return result

    index.embed = embed
    # Three succeed, five in a row fail; the other four are left alone.
    assert len(index.rebuild()) == 8
    assert index.status() == "failed"
    with pytest.raises(HTTPException):
        index.found()
    assert index.rebuild(after=15) == []

    index.embed = original
    index.down = False
    # What is indexed is not paid for again.
    assert index.rebuild(after=60) == names[3:]
    assert index.status() == "ready"
    assert index.found() == names


def test_many_things_that_fail_do_not_keep_the_rest_out_forever(index):
    bad = [f"a-monster-{number}" for number in range(7)]
    index.add(*bad, "z-lamp")
    index.bad = {"monster"}
    index.status("pending")
    # They look like an outage at first, but come last afterwards.
    index.rebuild()
    assert index.status() == "failed"
    index.rebuild(after=600)
    assert index.status() == "partial"
    assert index.found() == ["z-lamp"]


def test_nothing_indexed_is_a_failure_not_an_empty_result(index):
    index.add("lamp")
    index.down = True
    index.status("pending")
    index.rebuild()
    assert index.status() == "failed"
    # A failed index is worth trying again soon, however often it failed.
    for _ in range(8):
        assert index.rebuild(after=10 * 60) == ["lamp"]


def test_reactivation_indexes_only_what_changed_while_suspended(index):
    index.add("lamp", "old", "gone")
    index.status("pending")
    index.rebuild()
    assert index.found() == ["gone", "lamp", "old"]

    def set_status(status):
        with index.sessions() as session:
            update_tenant(session, "alpha", status=status)
            session.commit()

    set_status("suspended")
    with tenant_scope("alpha"), actor_scope(OPERATOR), index.sessions() as session:
        delete_thing(session, "urn:test:gone")
        session.commit()
    index.add("new")
    assert index.rebuild() == []
    set_status("active")
    assert index.status() == "pending"
    assert index.rebuild() == ["new"]
    assert index.status() == "ready"
    assert index.found() == ["lamp", "new", "old"]


def test_another_embedding_model_replaces_every_entry_at_once(index):
    index.add("lamp", "monster")
    index.status("pending")
    index.bad = {"monster"}
    index.rebuild()
    assert index.status() == "partial"
    with index.sessions() as session:
        # As assigning another profile does. It does not wait for a retry.
        session.execute(
            update(Tenant)
            .where(Tenant.id == "alpha")
            .values(embedding_signature="other", index_status="pending")
        )
        session.commit()
    with tenant_scope("alpha"), index.sessions() as session:
        session.execute(
            update(SearchIndexChunk).values(metadata_json={"embeddingSignature": "other"})
        )
        session.commit()
    assert index.rebuild() == ["lamp", "monster"]
    assert index.status() == "partial"
    assert index.found() == ["lamp"]
