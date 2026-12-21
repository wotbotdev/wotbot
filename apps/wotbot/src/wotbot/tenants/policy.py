"""Tenant restrictions supplement actor scopes. Bind after resolving the tenant."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal, get_args

from fastapi import HTTPException

from wotbot.tenants.context import current_tenant_id

Feature = Literal[
    "external_discovery",
    "thing_operations",
    "code_execution",
    "automation",
    "virtual_things",
    "panels",
]
FEATURES = get_args(Feature)

TOOL_FEATURES = {
    "external_discovery": {
        "discover_external",
        "sources_search",
        "onboard_candidate",
        "register_external_source",
    },
    "thing_operations": {"wot_write_property", "wot_invoke_action"},
    "code_execution": {"run_code", "create_analysis_job"},
    "automation": {
        "create_prompt_job",
        "create_record_prompt_job",
        "create_analysis_job",
        "list_jobs",
        "run_job_now",
        "ask_job_user",
        "submit_job_record",
        "delete_job",
        "intent.jobs",
    },
    "virtual_things": {
        "create_virtual_thing",
        "activate_virtual_thing",
        "delete_virtual_thing",
        "add_virtual_property",
        "add_virtual_action",
        "add_virtual_event",
        "emit_virtual_thing_event",
        "intent.virtual_things",
        "create_record_prompt_job",
    },
    "panels": {"create_web_interface"},
}


@dataclass(frozen=True)
class Policy:
    tenant_id: str
    disabled: frozenset[str] = frozenset()
    profile: str | None = None
    status: str = "active"
    index_status: str = "ready"
    signature: str | None = None
    title: str | None = None

    def allows(self, *features: str) -> bool:
        return self.status == "active" and not self.disabled.intersection(features)

    def permits_tool(self, name: str) -> bool:
        return self.allows() and not any(name in TOOL_FEATURES[f] for f in self.disabled)

    def require(self, *features: str) -> None:
        if not self.allows(*features):
            raise HTTPException(
                403,
                "Tenant suspended"
                if self.status != "active"
                else "Feature disabled for this tenant",
            )


_bound: ContextVar[Policy | None] = ContextVar("tenant_policy", default=None)


def current_policy() -> Policy:
    policy = _bound.get()
    tenant = current_tenant_id()
    if policy is not None and policy.tenant_id == tenant:
        return policy
    return Policy(tenant)


@contextmanager
def policy_scope(policy: Policy):
    """Bind policy only for this unit of work in a long-lived worker."""
    policy.require()
    token = _bound.set(policy)
    try:
        yield
    finally:
        _bound.reset(token)


def from_row(row) -> Policy:
    return Policy(
        row.id,
        frozenset(f for f in FEATURES if not row.features.get(f, True)),
        row.inference_profile,
        row.status,
        row.index_status,
        row.embedding_signature,
        getattr(row, "title", None),
    )


def load_policy(tenant_id: str, factory=None) -> Policy:
    from wotbot.core.database import get_session_factory
    from wotbot.tenants.models import Tenant

    with (factory or get_session_factory())() as session:
        row = session.get(Tenant, tenant_id)
        if row is None:
            raise HTTPException(404, "Tenant not found")
        return from_row(row)


async def activate(factory=None) -> Policy:
    policy = await asyncio.to_thread(load_policy, current_tenant_id(), factory)
    policy.require()
    _bound.set(policy)
    return policy


def _refresh_bound(policy: Policy) -> Policy:
    policy.require()
    previous = _bound.get()
    # The graph and tools were built with credentials from the original profile.
    # Never rebind a stale graph, even if a node catches this exception and retries.
    if previous and previous.tenant_id == policy.tenant_id and previous.profile != policy.profile:
        raise HTTPException(409, "The inference profile changed. Start a new run.")
    _bound.set(policy)
    return policy


def refresh_sync() -> None:
    if _bound.get() is not None:
        _refresh_bound(load_policy(current_tenant_id()))


async def refresh() -> Policy:
    if _bound.get() is not None:
        return _refresh_bound(await asyncio.to_thread(load_policy, current_tenant_id()))
    return current_policy()


async def authorize_request(request) -> None:
    policy = await activate(getattr(request.app.state, "orm_session_factory", None))
    path = getattr(request.scope.get("route"), "path", request.url.path)
    if request.method == "DELETE":
        return
    if path.startswith("/api/discovery/"):
        policy.require("external_discovery")
    elif path.startswith(("/api/panels", "/api/panel-validation")) and not path.endswith("/render"):
        policy.require("panels")
    elif path.startswith("/api/virtual-things/"):
        policy.require("virtual_things")
        if "/actions/" in path:
            policy.require("thing_operations")
    elif path.startswith("/jobs") and not path.endswith("/cancel"):
        policy.require("automation")
    elif path in ("/api/wot/runtime/write-property", "/api/wot/runtime/invoke-action"):
        policy.require("thing_operations")


def job_features(job) -> list[str]:
    needed = ["automation"]
    if job.action_kind == "analysis":
        needed.append("code_execution")
    if job.output_kind == "structured_record":
        needed.append("virtual_things")
    return needed
