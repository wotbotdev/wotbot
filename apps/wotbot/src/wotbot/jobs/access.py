"""Who may see a job, and whom it acts for when it runs.

Jobs are private to whoever created them: the signed-in user, or the API key
that invoked the agent (a key a user created also counts as that user). People
with ``jobs:manage`` (tenant admins) see and manage every job of the tenant.

A run acts for the job's owner with their current rights, so a job can never
do more than its owner may do now. If the owner was deactivated or deleted, or
the key revoked, the job no longer runs. Jobs without an owner were created by
the operator (no sign-in, or before jobs had owners) and run as the operator.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from wotbot.auth.actor import OPERATOR, Actor, actor_for
from wotbot.auth.providers import get_account_principal, get_agent_principal


def _owner(job: Any) -> tuple[str | None, str | None]:
    if isinstance(job, Mapping):
        return job.get("owner_user_id"), job.get("owner_api_key_id")
    return job.owner_user_id, job.owner_api_key_id


def may_see_job(job: Any, actor: Actor | None) -> bool:
    """Whether ``actor`` may see and manage ``job`` (a Job or its JSON form)."""
    if actor is None:
        return False
    if actor.can("jobs:manage"):
        return True
    owner_user_id, owner_api_key_id = _owner(job)
    return (owner_user_id is not None and owner_user_id == actor.user_id) or (
        owner_api_key_id is not None and owner_api_key_id == actor.api_key_id
    )


def job_actor(job: Any, *, session_factory=None) -> Actor | None:
    """Whom a run of ``job`` acts for, with their current rights; None if nobody."""
    if getattr(job, "requires_reassignment", False):
        return None
    owner_user_id, owner_api_key_id = _owner(job)
    if owner_api_key_id is not None:
        principal = get_agent_principal(owner_api_key_id, session_factory=session_factory)
    elif owner_user_id is not None:
        principal = get_account_principal(owner_user_id, session_factory=session_factory)
    else:
        return OPERATOR
    from wotbot.tenants.context import current_tenant_id

    return (
        actor_for(principal)
        if principal is not None and principal.tenant_id == current_tenant_id()
        else None
    )
