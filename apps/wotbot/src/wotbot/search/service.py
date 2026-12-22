from __future__ import annotations

import logging
from typing import Any

from fastapi import HTTPException
from openai import OpenAIError
from sqlalchemy.orm import Session

from wotbot.catalog.store import get_thing
from wotbot.core.config import Settings
from wotbot.tenants.policy import refresh
from wotbot.tenants.profiles import signature, resolve
from wotbot.search.embeddings import create_openai_embeddings
from wotbot.search.vector_store import SearchVectorStore

logger = logging.getLogger(__name__)


def _coerce_string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []

    items: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            items.append(item)
    return items


class ThingSearchService:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._profiles: dict[str, ThingSearchService] = {}
        self._embeddings = (
            create_openai_embeddings(
                base_url=self._settings.OPENAI_EMBEDDING_API_BASE_URL,
                api_key=self._settings.OPENAI_EMBEDDING_API_KEY,
                model=self._settings.OPENAI_EMBEDDING_MODEL,
            )
            if self._settings.OPENAI_EMBEDDING_API_KEY
            else None
        )
        self._vector_store = SearchVectorStore(
            embeddings=self._embeddings,
            embedding_dimensions=self._settings.SEARCH_VECTOR_DIMENSIONS,
        )

    async def search(self, query: str, k: int = 5) -> list[dict[str, Any]]:
        policy = await refresh()
        selected = self
        if policy.profile:
            if policy.profile not in self._profiles:
                self._profiles[policy.profile] = ThingSearchService(
                    resolve(self._settings, policy.profile)
                )
            selected = self._profiles[policy.profile]
        expected = signature(selected._settings)
        # A partial index lacks only Things that could not be indexed.
        if policy.index_status not in ("ready", "partial") or (
            policy.signature and policy.signature != expected
        ):
            raise HTTPException(503, "Tenant search index is not ready")
        try:
            results = await selected._vector_store.query_similar(
                query,
                limit=k,
                embedding_timeout=self._settings.search_query_timeout_seconds,
            )
        except (TimeoutError, OpenAIError) as exc:
            logger.warning("Embedding server unavailable for search: %s", type(exc).__name__)
            raise HTTPException(503, "Thing search is unavailable: no embeddings") from exc
        if any(
            result.metadata.get("embeddingSignature", expected) != expected for result in results
        ):
            raise HTTPException(503, "Tenant search index has incompatible embeddings")
        return [
            {
                "id": result.metadata.get("id", ""),
                "title": result.metadata.get("title", ""),
                "description": result.metadata.get("description", ""),
                "tags": result.metadata.get("tags", []),
                "score": round(result.score, 4),
                "summary": result.document,
            }
            for result in results
        ]

    async def get_index_status(
        self,
        thing_id: str,
        document_hash: str,
    ) -> dict[str, Any]:
        entry = await self._vector_store.get_device_chunk(thing_id)
        if entry is None:
            return {"thing_id": thing_id, "indexed": False}

        summary = entry.page_content if entry.page_content.strip() else None
        metadata = entry.metadata
        td_hash = metadata.get("tdHash", "")
        td_hash_match = bool(td_hash) and td_hash == document_hash
        return {
            "thing_id": thing_id,
            "indexed": True,
            "stale": not td_hash_match,
            "indexed_at": metadata.get("indexedAt"),
            "summary_source": metadata.get("summarySource"),
            "summary_model": metadata.get("summaryModel"),
            "prompt_version": metadata.get("promptVersion"),
            "td_hash_match": td_hash_match,
            "summary": summary,
            "location_candidates": _coerce_string_list(metadata.get("locationCandidates")),
            "property_names": _coerce_string_list(metadata.get("propertyNames")),
            "action_names": _coerce_string_list(metadata.get("actionNames")),
            "event_names": _coerce_string_list(metadata.get("eventNames")),
        }

    @property
    def vector_store(self) -> SearchVectorStore:
        return self._vector_store

    async def close(self) -> None:
        for service in self._profiles.values():
            await service.close()
        self._profiles.clear()
        if self._embeddings is not None:
            await self._embeddings.close()


class SearchQueryService:
    def __init__(
        self,
        session: Session,
        search_service: ThingSearchService,
    ) -> None:
        self._session = session
        self._search_service = search_service

    async def search(self, *, query: str, k: int) -> dict[str, Any]:
        items = await self._search_service.search(query=query, k=k)
        return {"items": items, "query": query}

    async def get_index_status(self, thing_id: str) -> dict[str, Any]:
        thing = get_thing(self._session, thing_id)
        if thing is None:
            raise HTTPException(status_code=404, detail="Thing not found")

        return await self._search_service.get_index_status(
            thing_id,
            thing.document_hash,
        )
