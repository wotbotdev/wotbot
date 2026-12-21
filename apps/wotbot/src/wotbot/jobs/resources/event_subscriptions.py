from __future__ import annotations

import asyncio
import logging
from contextlib import nullcontext

from fastapi import HTTPException

from wotbot.auth.actor import OPERATOR, Actor, actor_scope, current_actor
from wotbot.clients.wot_runtime import WotRuntimeClient
from wotbot.jobs.access import job_actor, why_nobody
from wotbot.jobs.resources.constants import RESOURCE_EVENT_SUBSCRIPTION
from wotbot.jobs.resources.health import mark_resource_health
from wotbot.jobs.schemas import CreateJobRequest, EventTrigger, Job
from wotbot.jobs.stores import JobStore
from wotbot.jobs.subscriptions import subscription_id_from_response
from wotbot.tenants.context import tenant_scope

logger = logging.getLogger(__name__)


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
        """Renew the subscriptions of every job, or of one tenant's jobs.

        For one tenant a failure is raised, so that the caller tries again.
        Otherwise it is logged and does not affect the other jobs.
        """
        strict = only_tenant is not None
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
                    # Forget it only once it is gone, so the next sync tries again.
                    if job.subscription_id and await self._stop_stale(job, strict=strict):
                        await self._repo.set_subscription_id(job.id, None)
                    continue
                actor = await asyncio.to_thread(job_actor, job)
                synced += await self._sync_job(job, actor, strict=strict)
        return synced

    async def _sync_job(self, job: Job, actor: Actor | None, *, strict: bool = False) -> int:
        if job.subscription_id:
            # Even if another job shares it: every enabled job is synced, and
            # each then subscribes again.
            await self._stop_stale(job, strict=strict)

        if actor is None:
            await self._repo.set_subscription_id(job.id, None)
            reason = await asyncio.to_thread(why_nobody, job)
            await mark_resource_health(
                self._repo,
                job.id,
                RESOURCE_EVENT_SUBSCRIPTION,
                "degraded",
                f"The job is not subscribed to its event: {reason}",
            )
            return 0
        try:
            subscription_response = await self._subscribe(job.trigger, actor)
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

    async def _stop_stale(self, job: Job, *, strict: bool) -> bool:
        try:
            await self._stop(job.subscription_id)
        except Exception as exc:
            if strict:
                raise
            logger.warning(
                "Failed to remove stale runtime subscription for job %s: %s",
                job.id,
                exc,
            )
            return False
        return True

    async def subscribe_event_request(self, request: CreateJobRequest) -> dict:
        """Subscribe for a new job, which will belong to the caller."""
        return await self._subscribe(request.trigger)

    async def subscribe_event_job(self, job: Job, trigger: EventTrigger | None = None) -> dict:
        """Subscribe ``job`` (to ``trigger``, if it is about to change) for its owner.

        The job runs for its owner, so an admin who edits or enables it must not
        subscribe it to a Thing only they can see, or in their own name.
        """
        actor = await asyncio.to_thread(job_actor, job)
        if actor is None:
            reason = await asyncio.to_thread(why_nobody, job)
            raise ValueError(f"The job cannot subscribe to its event: {reason}")
        return await self._subscribe(trigger or job.trigger, actor)

    async def remove(self, subscription_id: str, *, job_id: str | None = None) -> None:
        """Stop the subscription of job ``job_id``, whoever manages the job.

        Jobs of one owner that wait for the same event share a subscription, so
        it stays for as long as another enabled job uses it.
        """
        users = await self._repo.list_event_jobs_for_subscription(subscription_id)
        if any(job.id != job_id for job in users):
            return
        await self._stop(subscription_id)

    async def _stop(self, subscription_id: str) -> None:
        # The runtime client lets people stop only what they started themselves
        # and otherwise does nothing. Who may manage the job is already settled
        # here, so an admin can stop the subscription of a member's job.
        with actor_scope(OPERATOR):
            await self._runtime_client.remove_subscription(subscription_id=subscription_id)

    async def _subscribe(self, trigger: object, actor: Actor | None = None) -> dict:
        if not isinstance(trigger, EventTrigger):
            raise ValueError("event subscription requires event trigger")
        with actor_scope(actor) if actor else nullcontext():
            owner = current_actor()
            if owner is None or not owner.can("things:read"):
                raise HTTPException(403, "Event jobs require things:read")
            return await self._runtime_client.subscribe_event(
                thing_id=trigger.thing_id,
                event_name=trigger.event_name,
                subscription_input=trigger.subscription_input,
            )
