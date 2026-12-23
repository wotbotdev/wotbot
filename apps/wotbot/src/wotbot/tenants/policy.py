"""Tenant restrictions supplement actor scopes. Bind after resolving the tenant."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal, get_args

from fastapi import HTTPException

from wotbot.core.config import get_settings
from wotbot.tenants.context import current_tenant_id

Feature = Literal[
    "external_discovery",
    "thing_operations",
    "code_execution",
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
    "code_execution": {"run_code"},
    "virtual_things": {
        "create_virtual_thing",
        "activate_virtual_thing",
        "delete_virtual_thing",
        "add_virtual_property",
        "add_virtual_action",
        "add_virtual_event",
        "emit_virtual_thing_event",
        "intent.virtual_things",
    },
    "panels": {"create_web_interface", "get_web_interface", "panel_search", "panel_get"},
    # Not a tenant feature: only a deployment can leave the RDF service out.
    "rdf": {"things_sparql", "describe_rdf_schema"},
}

# Features served by a container that a deployment can leave out, with their setting.
DEPLOYMENT_SWITCHES = {
    "code_execution": "code_execution_enabled",
    "virtual_things": "virtual_things_enabled",
    "panels": "panels_enabled",
    "rdf": "rdf_enabled",
}


def deployment_disabled() -> frozenset[str]:
    """Features this deployment runs without, whatever a tenant's settings say."""
    settings = get_settings()
    return frozenset(
        name for name, setting in DEPLOYMENT_SWITCHES.items() if not getattr(settings, setting)
    )


@dataclass(frozen=True)
class Policy:
    tenant_id: str
    disabled: frozenset[str] = frozenset()
    profile: str | None = None
    status: str = "active"
    index_status: str = "ready"
    signature: str | None = None
    title: str | None = None

    @property
    def unavailable(self) -> frozenset[str]:
        return self.disabled | deployment_disabled()

    def allows(self, *features: str) -> bool:
        return self.status == "active" and not self.unavailable.intersection(features)

    def permits_tool(self, name: str) -> bool:
        return self.allows() and not any(name in TOOL_FEATURES[f] for f in self.unavailable)

    def require(self, *features: str) -> None:
        if not self.allows(*features):
            if self.status != "active":
                detail = "Tenant suspended"
            elif deployment_disabled().intersection(features):
                detail = "Feature not available in this deployment"
            else:
                detail = "Feature disabled for this tenant"
            raise HTTPException(403, detail)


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
    elif path in ("/api/wot/runtime/write-property", "/api/wot/runtime/invoke-action"):
        policy.require("thing_operations")
