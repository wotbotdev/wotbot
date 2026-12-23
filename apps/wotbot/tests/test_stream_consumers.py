"""The consumers that keep search and the knowledge graph up to date with the catalog.

An event is acknowledged only once it was processed; until then it stays pending
and is claimed again, so an outage delays an update but does not lose it.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from redis.exceptions import ConnectionError, ResponseError

from wotbot.core import stream_runtime
from wotbot.core.config import get_settings
from wotbot.core.stream_runtime import StreamConsumerState, ensure_stream_group
from wotbot.rdf.consumer import RdfStreamConsumer
from wotbot.thing_indexer import consumer as search_consumer


class FakeStream:
    """One stream with one group: new entries, pending entries and acknowledgements."""

    def __init__(self, *entries: tuple[str, dict[str, str]], stale: tuple = ()) -> None:
        self.new = list(entries)
        self.stale = list(stale)
        self.acked: list[str] = []
        self.closed = 0

    async def xgroup_create(self, **_kwargs) -> None:
        raise ResponseError("BUSYGROUP Consumer Group name already exists")

    async def xautoclaim(self, *_args, start_id: str, count: int):
        # One entry a page, so that a claim has to follow the cursor.
        page, self.stale = self.stale[:1], self.stale[1:]
        return ("1-0" if self.stale else "0-0"), page, []

    async def xreadgroup(self, *, streams: dict[str, str], **_kwargs):
        await asyncio.sleep(0)
        entries, self.new = self.new, []
        return [(next(iter(streams)), entries)] if entries else []

    async def xack(self, _stream: str, _group: str, entry_id: str) -> None:
        self.acked.append(entry_id)

    async def aclose(self) -> None:
        self.closed += 1


def entry(entry_id: str, thing_id: str) -> tuple[str, dict[str, str]]:
    return entry_id, {"event_json": json.dumps({"eventType": "create", "id": thing_id})}


@pytest.fixture(params=["search", "rdf"])
def start(request, monkeypatch):
    """Runs a consumer against the given connections until `until` things were tried."""

    def run(connections: list, *, until: int, failing: frozenset[str] = frozenset()):
        stop = asyncio.Event()
        tried: list[str] = []

        async def process_event(event: dict) -> None:
            tried.append(event["id"])
            if len(tried) >= until:
                stop.set()
            if event["id"] in failing:
                raise RuntimeError("database is down")

        async def nothing() -> None:
            return None

        service = SimpleNamespace(
            process_event=process_event, start=nothing, close=nothing, maintain=nothing
        )
        settings = get_settings().model_copy(
            update={"search_indexer_retry_seconds": 0, "rdf_events_retry_seconds": 0}
        )
        state = StreamConsumerState()
        if request.param == "search":
            monkeypatch.setattr(search_consumer, "TenantIndexer", lambda *_a, **_k: service)
            consumer = search_consumer.ThingIndexerStreamConsumer(settings=settings, state=state)
        else:
            consumer = RdfStreamConsumer(settings=settings, state=state, rdf_store=service)
        monkeypatch.setattr(stream_runtime.redis, "from_url", lambda *_a, **_k: connections.pop(0))

        async def main() -> None:
            await asyncio.wait_for(consumer.run_forever(stop), timeout=5)
            await consumer.close()

        asyncio.run(main())
        assert state.loop_running is False
        return tried, state

    return run


def test_processed_events_are_acknowledged(start) -> None:
    stream = FakeStream(entry("1-0", "urn:a"), entry("2-0", "urn:b"))
    tried, state = start([stream], until=2)
    assert tried == ["urn:a", "urn:b"]
    assert stream.acked == ["1-0", "2-0"]
    assert (state.last_entry_id, state.last_error) == ("2-0", "")
    assert stream.closed == 1


def test_a_failed_event_stays_pending_and_does_not_block_the_next(start) -> None:
    stream = FakeStream(entry("1-0", "urn:bad"), entry("2-0", "urn:good"))
    tried, _state = start([stream], until=2, failing=frozenset({"urn:bad"}))
    assert tried == ["urn:bad", "urn:good"]
    assert stream.acked == ["2-0"]


@pytest.mark.parametrize("fields", [{}, {"event_json": "{"}, {"event_json": "{}"}])
def test_an_unreadable_event_is_reported_once_and_dropped(start, caplog, fields) -> None:
    stream = FakeStream(("1-0", fields), entry("2-0", "urn:good"))
    tried, _state = start([stream], until=1)
    assert tried == ["urn:good"]
    assert stream.acked == ["1-0", "2-0"]  # acknowledged, so never claimed again
    assert caplog.text.count("dropped unreadable entry 1-0") == 1


def test_every_pending_event_is_claimed_before_new_ones(start) -> None:
    stream = FakeStream(
        entry("9-0", "urn:new"), stale=(entry("1-0", "urn:x"), entry("2-0", "urn:y"))
    )
    tried, _state = start([stream], until=3)
    assert tried == ["urn:x", "urn:y", "urn:new"]
    assert stream.acked == ["1-0", "2-0", "9-0"]


def test_a_lost_connection_is_retried(start) -> None:
    class Unreachable(FakeStream):
        async def xgroup_create(self, **_kwargs) -> None:
            raise ConnectionError("connection refused")

    down, up = Unreachable(), FakeStream(entry("1-0", "urn:a"))
    tried, state = start([down, up], until=1)
    assert tried == ["urn:a"]
    assert (down.closed, up.acked) == (1, ["1-0"])
    assert state.last_error == ""


def test_only_an_existing_group_is_not_an_error() -> None:
    class NoPermission(FakeStream):
        async def xgroup_create(self, **_kwargs) -> None:
            raise ResponseError("NOPERM this user has no permissions")

    asyncio.run(ensure_stream_group(FakeStream(), stream="s", group="g"))
    with pytest.raises(ResponseError, match="NOPERM"):
        asyncio.run(ensure_stream_group(NoPermission(), stream="s", group="g"))


def test_search_and_rdf_each_get_every_event(monkeypatch) -> None:
    # Consumers of one group share its events; both indexers need all of them.
    monkeypatch.setattr(search_consumer, "TenantIndexer", lambda *_a, **_k: None)
    settings, state = get_settings(), StreamConsumerState()
    search = search_consumer.ThingIndexerStreamConsumer(settings=settings, state=state)
    rdf = RdfStreamConsumer(settings=settings, state=state, rdf_store=None)
    assert search._config.stream == rdf._config.stream == settings.thing_events_stream
    assert search._config.group != rdf._config.group


def test_the_password_of_the_stream_server_is_not_logged(start, caplog, monkeypatch) -> None:
    monkeypatch.setenv("REDIS_URL", "redis://user:hunter2@valkey:6379")
    get_settings.cache_clear()
    with caplog.at_level("INFO"):
        start([FakeStream(entry("1-0", "urn:a"))], until=1)
    get_settings.cache_clear()
    assert "valkey:6379" in caplog.text
    assert "hunter2" not in caplog.text
