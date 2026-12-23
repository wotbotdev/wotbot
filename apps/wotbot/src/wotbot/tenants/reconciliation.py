"""Apply committed tenant policy changes to live resources, with durable retries.

Today that means one thing: when a tenant is suspended, stop its running agent
turns. The change is acknowledged once that is done, and retried until then.
"""

import asyncio
import logging
from contextlib import asynccontextmanager

from psycopg import AsyncConnection
from sqlalchemy import select

from wotbot.core.config import get_settings
from wotbot.core.database import get_session_factory, psycopg_conninfo
from wotbot.tenants.models import Tenant

logger = logging.getLogger(__name__)


async def reconcile_tenant(state, tenant_id: str) -> None:
    """Only acknowledge the change we read. A concurrent edit stays pending."""
    try:
        # Use a session lock across API replicas. No open transaction while
        # cancelling runs. A crash releases the lock.
        async with await AsyncConnection.connect(
            psycopg_conninfo(get_settings().registry_database_url), autocommit=True
        ) as conn:
            lock = await conn.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s, 18))", (tenant_id,)
            )
            acquired = await lock.fetchone()
            if not acquired or not acquired[0]:
                return
            cursor = await conn.execute(
                "SELECT status, reconcile_id FROM tenants WHERE id = %s AND reconcile_id IS NOT NULL",
                (tenant_id,),
            )
            row = await cursor.fetchone()
            if not row:
                return
            status, revision = row
            if status == "suspended":
                threads = await conn.execute(
                    "SELECT id FROM threads WHERE tenant_id = %s", (tenant_id,)
                )
                registry = getattr(state, "run_registry", None)
                for (tid,) in await threads.fetchall():
                    if registry is not None:
                        registry.cancel(tid)
            await conn.execute(
                "UPDATE tenants SET reconcile_id = NULL WHERE id = %s AND reconcile_id = %s",
                (tenant_id, revision),
            )
    except Exception:
        logger.exception("Tenant %s policy sync failed. Will retry.", tenant_id)


def _pending() -> list[str]:
    with get_session_factory()() as session:
        return list(session.scalars(select(Tenant.id).where(Tenant.reconcile_id.is_not(None))))


async def retry_pending(state) -> None:
    for tenant_id in await asyncio.to_thread(_pending):
        await reconcile_tenant(state, tenant_id)


@asynccontextmanager
async def reconciliation_worker(state):
    async def poll():
        while True:
            await asyncio.sleep(15)
            try:
                await retry_pending(state)
            except Exception:
                logger.exception("Could not check for pending tenant policy changes")

    task = asyncio.create_task(poll())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
