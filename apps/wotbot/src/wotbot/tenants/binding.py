"""Bind the tenant of an authenticated principal to the current task."""

from __future__ import annotations

from typing import Protocol

from wotbot.tenants.context import (
    bind_platform,
    bind_all_tenants,
    bind_tenant,
)


class Principal(Protocol):
    auth_type: str
    tenant_id: str | None


def bind_principal_tenant(principal: Principal) -> None:
    """Make the principal's tenant the active one for the current task.

    Workspace keys carry one tenant. Platform credentials bind no tenant.
    Internal services (the WoT runtime, virtual servient) read across tenants.
    """
    if principal.auth_type == "service":
        bind_all_tenants()
        return
    if principal.tenant_id is None:
        bind_platform()
    else:
        bind_tenant(principal.tenant_id)


# Only the internal UI in development mode can choose a workspace.
TENANT_HEADER = "X-WoTBot-Tenant"


def tenant_exists(tenant_id: str) -> bool:
    from wotbot.core.database import get_session_factory
    from wotbot.tenants.models import Tenant

    with get_session_factory()() as session:
        return session.get(Tenant, tenant_id) is not None


def bind_selected_tenant(tenant_id: str) -> None:
    """Bind a tenant a trusted caller selected for this request."""
    bind_tenant(tenant_id)
