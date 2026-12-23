from __future__ import annotations

import asyncio
import logging
from typing import Any

from wotbot.core.config import Settings
from wotbot.core.stream_runtime import StreamConfig, StreamConsumer, StreamConsumerState
from wotbot.search.vector_store import SearchVectorStore
from wotbot.thing_indexer.profiles import TenantIndexer

logger = logging.getLogger(__name__)


class ThingIndexerStreamConsumer(StreamConsumer):
    """Keeps the search index up to date with the catalog."""

    name = "Thing indexer"

    def __init__(
        self,
        *,
        settings: Settings,
        state: StreamConsumerState,
        vector_store: SearchVectorStore | None = None,
    ) -> None:
        super().__init__(
            StreamConfig(
                redis_url=settings.redis_url,
                stream=settings.thing_events_stream,
                group=settings.search_indexer_events_group,
                consumer=settings.search_indexer_events_consumer,
                batch_size=settings.search_indexer_batch_size,
                poll_block_ms=settings.search_indexer_poll_block_ms,
                claim_idle_ms=settings.search_indexer_claim_idle_ms,
                retry_seconds=settings.search_indexer_retry_seconds,
            ),
            state,
        )
        self._service = TenantIndexer(settings, vector_store=vector_store)

    async def start(self) -> None:
        await self._service.start()

    async def close(self) -> None:
        await super().close()
        await self._service.close()

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        maintenance = asyncio.create_task(self._service.maintain())
        try:
            await super().run_forever(stop_event)
        finally:
            maintenance.cancel()
            await asyncio.gather(maintenance, return_exceptions=True)

    async def process_event(self, event: dict[str, Any]) -> None:
        logger.info(
            "Thing indexer received event: %s for thing %s", event.get("eventType"), event.get("id")
        )
        await self._service.process_event(event)
