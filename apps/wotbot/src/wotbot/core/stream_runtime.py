"""Consuming the stream of Thing changes, shared by the search and RDF indexers.

An event is acknowledged only once it was processed. Until then it stays pending
and is claimed again, so an outage delays an update but does not lose it. An
event that cannot be read never will be, so it is reported once and dropped.
"""

from __future__ import annotations

import asyncio
import json
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

import redis.asyncio as redis
from redis.exceptions import ResponseError

from wotbot.core.config_report import strip_url_credentials

logger = logging.getLogger(__name__)

StreamEntries = list[tuple[str, dict[str, str]]]


@dataclass(frozen=True)
class StreamConfig:
    redis_url: str
    stream: str
    group: str
    consumer: str
    batch_size: int
    poll_block_ms: int
    claim_idle_ms: int
    retry_seconds: float


@dataclass
class StreamConsumerState:
    loop_running: bool = False
    last_error: str = ""
    last_entry_id: str = ""


async def ensure_stream_group(redis_client: redis.Redis, *, stream: str, group: str) -> None:
    try:
        await redis_client.xgroup_create(name=stream, groupname=group, id="0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


def parse_stream_event(fields: dict[str, str]) -> dict[str, Any]:
    payload = fields.get("event_json", "")
    if not payload:
        raise ValueError("Thing event stream entry is missing 'event_json'.")

    try:
        event = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Thing event stream entry contains invalid JSON: {exc}") from exc

    if not isinstance(event, dict):
        raise ValueError("Thing event stream entry must decode to an object.")
    if not event.get("id"):
        raise ValueError("Thing event stream entry is missing the Thing's 'id'.")

    return event


class StreamConsumer(ABC):
    """Reads the stream as one member of a consumer group until told to stop."""

    name: str

    def __init__(self, config: StreamConfig, state: StreamConsumerState) -> None:
        self._config = config
        self._state = state
        self._redis: redis.Redis | None = None

    @abstractmethod
    async def process_event(self, event: dict[str, Any]) -> None:
        """Apply one event. If it raises, the event is tried again later."""

    async def close(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()
            self._redis = None

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        self._state.loop_running = True
        self._state.last_error = ""
        try:
            while not stop_event.is_set():
                try:
                    await self._consume(await self._connect(), stop_event)
                except Exception as exc:
                    self._state.last_error = str(exc)
                    logger.error("%s consumer error: %s", self.name, exc)
                    logger.info("Retrying in %ss", self._config.retry_seconds)
                    await asyncio.sleep(self._config.retry_seconds)
                finally:
                    await StreamConsumer.close(self)
        finally:
            self._state.loop_running = False

    async def _connect(self) -> redis.Redis:
        config = self._config
        logger.info(
            "%s consumer connecting to Redis at %s...",
            self.name,
            strip_url_credentials(config.redis_url),
        )
        self._redis = redis.from_url(config.redis_url, decode_responses=True)
        await ensure_stream_group(self._redis, stream=config.stream, group=config.group)
        logger.info(
            "%s consumer reading stream '%s' with group '%s' as '%s'.",
            self.name,
            config.stream,
            config.group,
            config.consumer,
        )
        return self._redis

    async def _consume(self, redis_client: redis.Redis, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                entries = await self._claim_stale(redis_client) or await self._read(redis_client)
                await self._process(redis_client, entries)
            except Exception as exc:
                self._state.last_error = str(exc)
                logger.error("%s consumer inner loop error: %s", self.name, exc)
                await asyncio.sleep(2)

    async def _read(self, redis_client: redis.Redis) -> StreamEntries:
        records = await redis_client.xreadgroup(
            groupname=self._config.group,
            consumername=self._config.consumer,
            streams={self._config.stream: ">"},
            count=self._config.batch_size,
            block=self._config.poll_block_ms,
        )
        return [entry for _stream, entries in records or () for entry in entries]

    async def _claim_stale(self, redis_client: redis.Redis) -> StreamEntries:
        """Take over entries that were read but not acknowledged for a while."""
        next_start = "0-0"
        claimed: StreamEntries = []
        while True:
            next_start, entries, _deleted = await redis_client.xautoclaim(
                self._config.stream,
                self._config.group,
                self._config.consumer,
                self._config.claim_idle_ms,
                start_id=next_start,
                count=self._config.batch_size,
            )
            claimed.extend(entries)
            if next_start == "0-0" or not entries:
                return claimed

    async def _process(self, redis_client: redis.Redis, entries: StreamEntries) -> None:
        for entry_id, fields in entries:
            try:
                try:
                    event = parse_stream_event(fields)
                except ValueError as exc:
                    logger.error("%s dropped unreadable entry %s: %s", self.name, entry_id, exc)
                else:
                    await self.process_event(event)
                await redis_client.xack(self._config.stream, self._config.group, entry_id)
                self._state.last_entry_id = entry_id
                self._state.last_error = ""
            except Exception as exc:
                self._state.last_error = str(exc)
                logger.error("%s could not process entry %s: %s", self.name, entry_id, exc)
