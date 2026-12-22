"""Route events to tenant models and reconcile durable embedding changes.

A tenant's index is rebuilt when its embedding model changes or the tenant was
suspended. Search is unavailable meanwhile, so a rebuild keeps what it has done
and works around Things that cannot be indexed, such as one whose summary
exceeds the model's input limit. ``Tenant.index_status`` is

- ``pending`` or ``rebuilding`` until every Thing was tried,
- ``ready`` with all Things indexed,
- ``partial`` with some Things missing; search works, and they are retried,
- ``failed`` if nothing could be indexed or the model seems to be down.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from psycopg import AsyncConnection
from sqlalchemy import delete, func, or_, select

from wotbot.auth.actor import OPERATOR, actor_scope
from wotbot.catalog.models import Thing
from wotbot.core.database import get_session_factory, psycopg_conninfo
from wotbot.core.settings import Settings
from wotbot.search.models import SearchIndexChunk
from wotbot.tenants import DEFAULT_TENANT_ID, tenant_scope
from wotbot.tenants.models import Tenant
from wotbot.tenants.policy import from_row, policy_scope
from wotbot.tenants.profiles import resolve, signature
from wotbot.thing_indexer.service import ThingIndexerService

logger = logging.getLogger(__name__)

# So many Things failing in a row, none of which failed before, mean that the
# model is unavailable rather than that these Things are at fault.
_OUTAGE_AFTER = 5
_FIRST_RETRY_SECONDS = 60.0
# Every retry costs model calls. One that may restore search is worth more of
# them than one for Things that failed before and will probably fail again.
_MAX_RETRY_SECONDS = {"failed": 10 * 60.0, "partial": 24 * 60 * 60.0}


@dataclass
class _Retry:
    """What this worker remembers of an index that is not complete."""

    signature: str
    failed: set[str] = field(default_factory=set)
    attempts: int = 0
    not_before: float = 0.0

    def postpone(self, status: str) -> None:
        delay = _FIRST_RETRY_SECONDS * 2 ** min(self.attempts, 20)
        self.attempts += 1
        self.not_before = time.monotonic() + min(delay, _MAX_RETRY_SECONDS[status])


def _pending(settings: Settings, retries: dict[str, _Retry]) -> list[tuple[str, str]]:
    """The indexes to work on now. Marks them, unless search can go on."""
    pending = []
    with get_session_factory()() as session, session.begin():
        for tenant in session.scalars(select(Tenant).with_for_update(skip_locked=True)):
            if tenant.status != "active":
                continue
            try:
                expected = signature(resolve(settings, tenant.inference_profile))
            except ValueError:
                tenant.index_status = "failed"
                logger.error("Missing inference profile for tenant %s", tenant.id)
                continue
            if tenant.embedding_signature is None:
                # The pre-profile index used the deployment default.
                tenant.embedding_signature = signature(settings)
            if tenant.embedding_signature != expected or tenant.index_status == "pending":
                retries.pop(tenant.id, None)
                tenant.embedding_signature = expected
                tenant.index_status = "rebuilding"
            elif tenant.index_status == "ready":
                continue
            else:
                retry = retries.get(tenant.id)
                if retry and time.monotonic() < retry.not_before:
                    continue
                if tenant.index_status != "partial":
                    tenant.index_status = "rebuilding"
            pending.append((tenant.id, expected))
    return pending


def _outstanding(tenant_id: str, expected: str) -> list[str] | None:
    """The Things without a current index entry; None if the tenant changed.

    Entries of another embedding model or of deleted Things are removed. Those
    that are current stay, so a rebuild goes on where the last one stopped.
    """
    chunk_signature = SearchIndexChunk.metadata_json["embeddingSignature"].astext
    with get_session_factory()() as session, session.begin():
        tenant = session.get(Tenant, tenant_id, with_for_update=True)
        if (
            not tenant
            or tenant.status != "active"
            or tenant.index_status not in ("rebuilding", "partial")
            or tenant.embedding_signature != expected
        ):
            return None
        things = select(Thing.id).where(Thing.tenant_id == tenant_id)
        session.execute(
            delete(SearchIndexChunk).where(
                SearchIndexChunk.tenant_id == tenant_id,
                or_(
                    chunk_signature.is_distinct_from(expected),
                    SearchIndexChunk.thing_id.not_in(things),
                ),
            )
        )
        current = select(SearchIndexChunk.chunk_id).where(
            SearchIndexChunk.tenant_id == tenant_id,
            SearchIndexChunk.thing_id == Thing.id,
            SearchIndexChunk.metadata_json["tdHash"].astext == Thing.document_hash,
        )
        return list(session.scalars(things.where(~current.exists()).order_by(Thing.id)))


def _finish(tenant_id: str, expected: str, *, complete: bool, failed: bool) -> str | None:
    """Record how far the index got; None if the tenant changed meanwhile."""
    with get_session_factory()() as session, session.begin():
        tenant = session.get(Tenant, tenant_id, with_for_update=True)
        if (
            not tenant
            or tenant.index_status not in ("rebuilding", "partial")
            or tenant.embedding_signature != expected
        ):
            return None
        if complete and not failed:
            tenant.index_status = "ready"
        elif tenant.index_status != "partial":
            entries = session.scalar(
                select(func.count())
                .select_from(SearchIndexChunk)
                .where(SearchIndexChunk.tenant_id == tenant_id)
            )
            tenant.index_status = "partial" if complete and entries else "failed"
        return tenant.index_status


def _event(tenant_id: str, thing_id: str):
    # Load the current document so late events cannot embed another tenant's
    # payload after deletion/re-creation or overwrite a newer catalog version.
    with get_session_factory()() as session:
        tenant = session.get(Tenant, tenant_id)
        if tenant is None or tenant.status != "active":
            return None
        row = session.get(Thing, {"tenant_id": tenant_id, "id": thing_id})
        event = dict(row.document) if row else {}
        event.update(id=thing_id, tenantId=tenant_id, eventType="update" if row else "remove")
        return from_row(tenant), event


class TenantIndexer:
    def __init__(self, settings: Settings, vector_store=None):
        self.settings = settings
        self.services = {None: ThingIndexerService(settings, vector_store=vector_store)}
        self.service_lock = asyncio.Lock()
        self.retries: dict[str, _Retry] = {}

    async def start(self):
        await self.services[None].start()

    async def close(self):
        for service in self.services.values():
            await service.close()

    async def maintain(self) -> None:
        # Keep consuming live catalog events while a large tenant rebuilds.
        while True:
            try:
                await self.reconcile()
            except Exception:
                logger.exception("Could not reconcile tenant indexes")
            await asyncio.sleep(15)

    async def reconcile(self) -> None:
        pending = await asyncio.to_thread(_pending, self.settings, self.retries)
        for tenant_id, expected in pending:
            # A dedicated connection holds only an advisory lock, never an open
            # transaction, during inference. A crashed worker releases it.
            async with await AsyncConnection.connect(
                psycopg_conninfo(self.settings.registry_database_url), autocommit=True
            ) as conn:
                lock = await conn.execute(
                    "SELECT pg_try_advisory_lock(hashtextextended(%s, 17))", (tenant_id,)
                )
                acquired = await lock.fetchone()
                if not acquired or not acquired[0]:
                    continue
                with tenant_scope(tenant_id), actor_scope(OPERATOR):
                    await self._rebuild(tenant_id, expected)

    async def _rebuild(self, tenant_id: str, expected: str) -> None:
        retry = self.retries.get(tenant_id)
        if retry is None or retry.signature != expected:
            retry = _Retry(expected)
        complete = False
        failed: set[str] = set()
        try:
            ids = await asyncio.to_thread(_outstanding, tenant_id, expected)
            if ids is None:
                return
            # Those that failed before come last, so they hold up nothing else.
            ids.sort(key=retry.failed.__contains__)
            complete = await self._index_things(tenant_id, ids, retry.failed, failed)
        except Exception:
            logger.exception("Index rebuild failed for tenant %s", tenant_id)
        status = await asyncio.to_thread(
            _finish, tenant_id, expected, complete=complete, failed=bool(failed)
        )
        if status not in _MAX_RETRY_SECONDS:
            self.retries.pop(tenant_id, None)
            return
        retry.failed = failed if complete else retry.failed | failed
        retry.postpone(status)
        self.retries[tenant_id] = retry
        logger.warning(
            "The index of tenant %s is %s; not indexed: %s",
            tenant_id,
            status,
            ", ".join(sorted(retry.failed)) or "unknown",
        )

    async def _index_things(
        self, tenant_id: str, ids: list[str], known: set[str], failed: set[str]
    ) -> bool:
        """Index ``ids``, adding to ``failed``; whether all of them were tried."""
        new_failures = 0
        for position, thing_id in enumerate(ids, start=1):
            try:
                await self.process_event({"id": thing_id, "tenantId": tenant_id})
            except Exception as exc:
                logger.warning("Could not index %s of tenant %s: %s", thing_id, tenant_id, exc)
                failed.add(thing_id)
                new_failures += thing_id not in known
                if new_failures >= _OUTAGE_AFTER:
                    return position == len(ids)
            else:
                new_failures = 0
        return True

    async def process_event(self, event: dict[str, Any]):
        tenant_id = event.get("tenantId") or DEFAULT_TENANT_ID
        if not event.get("id"):
            return
        with tenant_scope(tenant_id), actor_scope(OPERATOR):
            data = await asyncio.to_thread(_event, tenant_id, event["id"])
            if data is None:
                return
            policy, latest = data
            name, expected = policy.profile, policy.signature
            async with self.service_lock:
                if name not in self.services:
                    service = ThingIndexerService(resolve(self.settings, name))
                    try:
                        await service.start()
                    except BaseException:
                        await service.close()
                        raise
                    self.services[name] = service
            service = self.services[name]
            if expected and signature(service.settings) != expected:
                raise RuntimeError("Embedding profile is out of sync")
            with policy_scope(policy):
                await service.process_event(latest)
