"""Logical tenants: several isolated organizations in one WoTBot deployment.

Always active. A single-organization deployment simply has one tenant,
``default``, which the migrations create and which cannot be deleted. See
``context`` for how the active tenant is tracked and ``orm`` for the central
query filter.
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
    ALL_TENANTS,
    TenantScoped,
    install_tenant_filter,
    tenant_filter_installed,
)

__all__ = [
    "ALL_TENANTS",
    "DEFAULT_TENANT_ID",
    "InvalidTenantIdError",
    "TenantScoped",
    "all_tenants_active",
    "all_tenants_scope",
    "bind_all_tenants",
    "bind_tenant",
    "current_tenant_id",
    "install_tenant_filter",
    "validate_tenant_id",
    "tenant_filter_installed",
    "tenant_scope",
]
