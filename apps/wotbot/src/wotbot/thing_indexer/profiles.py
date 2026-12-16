"""Route events to tenant models and reconcile durable embedding changes."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from psycopg import AsyncConnection
from sqlalchemy import delete, select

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


def _pending(settings: Settings) -> list[tuple[str, str]]:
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
            if tenant.embedding_signature != expected or tenant.index_status != "ready":
                tenant.embedding_signature = expected
                tenant.index_status = "rebuilding"
                pending.append((tenant.id, expected))
    return pending


def _snapshot(tenant_id: str, expected: str) -> list[str] | None:
    with get_session_factory()() as session, session.begin():
        tenant = session.get(Tenant, tenant_id, with_for_update=True)
        if (
            not tenant
            or tenant.status != "active"
            or tenant.index_status != "rebuilding"
            or tenant.embedding_signature != expected
        ):
            return None
        session.execute(delete(SearchIndexChunk).where(SearchIndexChunk.tenant_id == tenant_id))
        return list(session.scalars(select(Thing.id).where(Thing.tenant_id == tenant_id)))


def _finish(tenant_id: str, expected: str, status: str) -> None:
    with get_session_factory()() as session, session.begin():
        tenant = session.get(Tenant, tenant_id, with_for_update=True)
        if (
            tenant
            and tenant.index_status == "rebuilding"
            and tenant.embedding_signature == expected
        ):
            tenant.index_status = status


def _event(tenant_id: str, thing_id: str):
    # Load the current document so late events cannot embed another tenant's
    # payload after deletion/re-creation or overwrite a newer catalog version.
    with get_session_factory()() as session:
        tenant = session.get(Tenant, tenant_id)
        if tenant is None or tenant.status != "active":
            return None
        row = session.get(Thing, thing_id)
        event = dict(row.document) if row else {}
        event.update(id=thing_id, tenantId=tenant_id, eventType="update" if row else "remove")
        return from_row(tenant), event


class TenantIndexer:
    def __init__(self, settings: Settings, vector_store=None):
        self.settings = settings
        self.services = {None: ThingIndexerService(settings, vector_store=vector_store)}
        self.service_lock = asyncio.Lock()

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
        for tenant_id, expected in await asyncio.to_thread(_pending, self.settings):
            # A dedicated connection holds only an advisory lock, never an open
            # transaction, during inference. A crashed worker releases it.
            async with await AsyncConnection.connect(
                psycopg_conninfo(self.settings.DATABASE_URL), autocommit=True
            ) as conn:
                lock = await conn.execute(
                    "SELECT pg_try_advisory_lock(hashtextextended(%s, 17))", (tenant_id,)
                )
                acquired = await lock.fetchone()
                if not acquired or not acquired[0]:
                    continue
                try:
                    with tenant_scope(tenant_id), actor_scope(OPERATOR):
                        ids = await asyncio.to_thread(_snapshot, tenant_id, expected)
                        if ids is None:
                            continue
                        for thing_id in ids:
                            await self.process_event({"id": thing_id, "tenantId": tenant_id})
                except Exception:
                    logger.exception("Index rebuild failed for tenant %s", tenant_id)
                    await asyncio.to_thread(_finish, tenant_id, expected, "failed")
                else:
                    await asyncio.to_thread(_finish, tenant_id, expected, "ready")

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
