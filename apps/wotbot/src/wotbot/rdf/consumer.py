from __future__ import annotations

from typing import Any

from wotbot.core.config import Settings
from wotbot.core.stream_runtime import StreamConfig, StreamConsumer, StreamConsumerState
from wotbot.rdf.store import RdfStoreService


class RdfStreamConsumer(StreamConsumer):
    """Keeps the knowledge graph up to date with the catalog."""

    name = "RDF"

    def __init__(
        self,
        *,
        settings: Settings,
        state: StreamConsumerState,
        rdf_store: RdfStoreService,
    ) -> None:
        super().__init__(
            StreamConfig(
                redis_url=settings.redis_url,
                stream=settings.thing_events_stream,
                group=settings.rdf_events_group,
                consumer=settings.rdf_events_consumer,
                batch_size=settings.rdf_events_batch_size,
                poll_block_ms=settings.rdf_events_poll_block_ms,
                claim_idle_ms=settings.rdf_events_claim_idle_ms,
                retry_seconds=settings.rdf_events_retry_seconds,
            ),
            state,
        )
        self._rdf_store = rdf_store

    async def process_event(self, event: dict[str, Any]) -> None:
        await self._rdf_store.process_event(event)
