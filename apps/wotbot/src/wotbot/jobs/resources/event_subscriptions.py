from __future__ import annotations

import asyncio
import logging

from wotbot.auth.actor import OPERATOR, actor_scope
from wotbot.clients.wot_runtime import WotRuntimeClient
from wotbot.jobs.access import job_actor
from wotbot.jobs.resources.constants import RESOURCE_EVENT_SUBSCRIPTION
from wotbot.jobs.resources.health import mark_resource_health
from wotbot.jobs.schemas import CreateJobRequest, EventTrigger, Job
from wotbot.jobs.stores import JobStore
from wotbot.jobs.subscriptions import subscription_id_from_response
from wotbot.tenants.context import tenant_scope

logger = logging.getLogger(__name__)

_OWNER_GONE = (
    "Not subscribed: the job's owner has been deactivated or deleted. "
    "An administrator can delete the job."
)


class EventSubscriptionReconciler:
    """Keeps runtime event subscriptions aligned with enabled event jobs."""

    def __init__(
        self,
        *,
        repo: JobStore,
        runtime_client: WotRuntimeClient,
    ) -> None:
        self._repo = repo
        self._runtime_client = runtime_client

    async def sync(self, *, only_tenant: str | None = None) -> int:
        jobs = await self._repo.list_enabled_event_jobs()
        synced = 0
        for job in jobs:
            tenant_id = await self._repo.get_job_tenant(job.id)
            if tenant_id is None or (only_tenant and tenant_id != only_tenant):
                continue
            # Subscribe as when the job was created: in its tenant, for its
            # owner, so the subscription follows what the owner may see now.
            with tenant_scope(tenant_id):
                from wotbot.tenants.policy import load_policy, job_features

                policy = await asyncio.to_thread(load_policy, tenant_id)
                if not policy.allows(*job_features(job)):
                    if job.subscription_id:
                        with actor_scope(OPERATOR):
                            await self._runtime_client.remove_subscription(
                                subscription_id=job.subscription_id
                            )
                        await self._repo.set_subscription_id(job.id, None)
                    continue
                actor = await asyncio.to_thread(job_actor, job)
                with actor_scope(actor or OPERATOR):
                    synced += await self._sync_job(
                        job, owner_gone=actor is None, strict=only_tenant is not None
                    )
        return synced

    async def _sync_job(self, job: Job, *, owner_gone: bool, strict: bool = False) -> int:
        if job.subscription_id:
            try:
                await self._runtime_client.remove_subscription(
                    subscription_id=job.subscription_id,
                )
            except Exception as exc:
                if strict:
                    raise
                logger.warning(
                    "Failed to remove stale runtime subscription for job %s: %s",
                    job.id,
                    exc,
                )

        if owner_gone:
            await self._repo.set_subscription_id(job.id, None)
            await mark_resource_health(
                self._repo, job.id, RESOURCE_EVENT_SUBSCRIPTION, "degraded", _OWNER_GONE
            )
            return 0
        try:
            subscription_response = await self.subscribe_event_job(job)
            subscription_id = subscription_id_from_response(subscription_response)
            await self._repo.set_subscription_id(job.id, subscription_id)
            await mark_resource_health(
                self._repo,
                job.id,
                RESOURCE_EVENT_SUBSCRIPTION,
                "healthy",
            )
            return 1
        except Exception as exc:
            await mark_resource_health(
                self._repo,
                job.id,
                RESOURCE_EVENT_SUBSCRIPTION,
                "degraded",
                str(exc),
            )
            if strict:
                raise
            logger.error("Failed to sync subscription for job %s: %s", job.id, exc)
            return 0

    async def subscribe_event_request(self, request: CreateJobRequest) -> dict:
        if not isinstance(request.trigger, EventTrigger):
            raise ValueError("event subscription requires event trigger")
        return await self._runtime_client.subscribe_event(
            thing_id=request.trigger.thing_id,
            event_name=request.trigger.event_name,
            subscription_input=request.trigger.subscription_input,
        )

    async def subscribe_event_job(self, job: Job) -> dict:
        if not isinstance(job.trigger, EventTrigger):
            raise ValueError("event subscription requires event trigger")
        return await self._runtime_client.subscribe_event(
            thing_id=job.trigger.thing_id,
            event_name=job.trigger.event_name,
            subscription_input=job.trigger.subscription_input,
        )
