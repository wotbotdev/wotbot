"""Canonical authorization scopes for external API keys and service users."""

API_KEY_SCOPES: tuple[str, ...] = (
    "agent:invoke",
    "things:read",
    # Write properties and invoke actions of the Things shared with one for use
    # (of every Thing, for those who manage Things).
    "things:operate",
    "things:write",
    "things:delete",
    "search:read",
    "credentials:read",
    "credentials:write",
    "sources:manage",
    "keys:manage",
    # See and manage every job of the key's tenant, not only one's own.
    "jobs:manage",
    # Invite, change and remove the users of the key's own tenant.
    "users:manage",
    # Change the title, description and agent guidance of the key's own tenant.
    "tenant:manage",
    # Platform administration across tenants: create, change and delete any
    # tenant, act in any tenant (X-WoTBot-Tenant), and issue keys for any tenant.
    "platform:manage",
)

VALID_SCOPES = frozenset(API_KEY_SCOPES)

# Whoever may change or delete Things, manage their credentials, or run the
# platform sees and operates every Thing of the tenant; everyone else only the
# Things shared with them (wotbot.catalog.sharing).
THING_MANAGER_SCOPES: tuple[str, ...] = (
    "things:write",
    "things:delete",
    "credentials:read",
    "credentials:write",
    "platform:manage",
)

# Users get the scopes of their role. platform_admin is not assignable through
# the API: it is granted from PLATFORM_ADMIN_EMAILS at login.
ROLE_SCOPES: dict[str, tuple[str, ...]] = {
    "member": ("agent:invoke", "things:read", "things:operate", "search:read"),
    "admin": tuple(scope for scope in API_KEY_SCOPES if scope != "platform:manage"),
    "platform_admin": API_KEY_SCOPES,
}
ASSIGNABLE_ROLES: tuple[str, ...] = ("member", "admin")

SERVICE_SCOPES: dict[str, tuple[str, ...]] = {
    "wot_runtime": ("things:read",),
    "virtual_servient": ("things:read", "things:write", "things:delete"),
}
