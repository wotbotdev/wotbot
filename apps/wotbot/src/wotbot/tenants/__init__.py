"""Logical tenants: several isolated organizations in one WoTBot deployment.

Always active. A single-organization deployment simply has one tenant,
``default``, which the migrations create and which cannot be deleted. See
``context`` for how the active tenant is tracked, ``orm`` for the central query
filter and ``rls`` for the row-level security that enforces the same boundary
in Postgres.
"""

from wotbot.tenants.context import (
    DEFAULT_TENANT_ID,
    InvalidTenantIdError,
    all_tenants_active,
    all_tenants_scope,
    bind_all_tenants,
    bind_tenant,
    current_tenant_id,
    tenant_scope,
    validate_tenant_id,
)
from wotbot.tenants.orm import (
    TenantScoped,
    install_tenant_filter,
    tenant_filter_installed,
    tenant_key,
)

__all__ = [
    "DEFAULT_TENANT_ID",
    "InvalidTenantIdError",
    "TenantScoped",
    "all_tenants_active",
    "all_tenants_scope",
    "bind_all_tenants",
    "bind_tenant",
    "current_tenant_id",
    "install_tenant_filter",
    "tenant_filter_installed",
    "tenant_key",
    "tenant_scope",
    "validate_tenant_id",
]
