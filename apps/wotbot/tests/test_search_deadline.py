"""A Thing search does not hang when the embedding server is down."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from openai import APIConnectionError

from wotbot.agent.tools import wot_registry
from wotbot.core.settings import Settings
from wotbot.search.service import ThingSearchService


async def _never(query):
    await asyncio.sleep(60)


async def _refused(query):
    raise APIConnectionError(request=httpx.Request("POST", "http://embeddings"))


async def _ready():
    return None


@pytest.mark.parametrize("embed", [_never, _refused])
def test_search_gives_up_and_points_the_model_to_the_list(monkeypatch, embed):
    service = ThingSearchService(
        Settings(openai_embedding_api_key="key", search_query_timeout_seconds=0.05)
    )
    store = service.vector_store
    monkeypatch.setattr(store, "validate_schema", _ready)
    monkeypatch.setattr(store, "_embeddings", SimpleNamespace(aembed_query=embed))
    monkeypatch.setattr(wot_registry, "get_active_search_service", lambda: service)

    started = time.monotonic()
    with pytest.raises(HTTPException) as refusal:
        asyncio.run(service.search("lamp"))
    assert refusal.value.status_code == 503
    result = asyncio.run(wot_registry.things_search.ainvoke({"query": "lamp"}))
    assert time.monotonic() - started < 5
    assert result["items"] == []
    assert "things_list" in result["error"]
