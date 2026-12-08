"""Bind the tenant of an authenticated principal to the current task."""

from __future__ import annotations

from typing import Protocol

from wotbot.core.config import get_settings
from wotbot.tenants.context import (
    DEFAULT_TENANT_ID,
    bind_all_tenants,
    bind_tenant,
)


class Principal(Protocol):
    auth_type: str
    tenant_id: str | None


def tenants_enabled() -> bool:
    return get_settings().tenants_enabled


def bind_principal_tenant(principal: Principal) -> None:
    """Make the principal's tenant the active one for the current task.

    API keys carry exactly one tenant. Internal services (WoT runtime,
    virtual servient) read across all tenants. Does nothing while
    ``TENANTS_ENABLED`` is off.
    """
    if not tenants_enabled():
        return
    if principal.auth_type == "service":
        bind_all_tenants()
        return
    bind_tenant(principal.tenant_id or DEFAULT_TENANT_ID)


# Request header with which a trusted caller (the web UI) picks the tenant
# for one request, instead of the tenant its own key belongs to.
TENANT_HEADER = "X-WoTBot-Tenant"


def may_select_tenant(principal: object) -> bool:
    """Only tenant managers may act in a tenant other than their key's."""
    scopes = getattr(principal, "scopes", None)
    return scopes is None or "tenants:manage" in scopes


def tenant_exists(tenant_id: str) -> bool:
    from wotbot.core.database import get_session_factory
    from wotbot.tenants.models import Tenant

    with get_session_factory()() as session:
        return session.get(Tenant, tenant_id) is not None


def bind_selected_tenant(tenant_id: str) -> None:
    """Bind a tenant a trusted caller selected for this request."""
    if tenants_enabled():
        bind_tenant(tenant_id)
