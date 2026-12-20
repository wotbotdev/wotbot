"""The tenant a unit of work runs in.

The active tenant lives in a ``ContextVar`` so it follows asyncio tasks and
threads started with ``contextvars.copy_context`` without being passed through
every call. Code that runs outside any explicit scope (startup, workers that
have not been made tenant-aware yet) uses ``DEFAULT_TENANT_ID``, so
existing data and behavior stay in one well-defined tenant.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

DEFAULT_TENANT_ID = "default"

# Tenant IDs end up in database values, RDF graph names and URLs, so they are
# restricted to a conservative slug alphabet.
_TENANT_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")

_current_tenant_id: ContextVar[str | None] = ContextVar(
    "wotbot_tenant_id",
    default=None,
)
# Trusted internal services (the WoT runtime, the virtual servient) read Things
# of every tenant. They still write into ``current_tenant_id()``.
_all_tenants: ContextVar[bool] = ContextVar("wotbot_all_tenants", default=False)


class TenantRequiredError(RuntimeError):
    """Something that exists once per tenant was looked up across all tenants."""


class InvalidTenantIdError(ValueError):
    """Raised when a tenant ID does not match the allowed slug format."""


def validate_tenant_id(tenant_id: str) -> str:
    if not isinstance(tenant_id, str) or not _TENANT_ID_PATTERN.fullmatch(tenant_id):
        raise InvalidTenantIdError(
            "Tenant IDs must be 1-63 characters of lowercase letters, digits, "
            "'-' or '_', starting with a letter or digit"
        )
    return tenant_id


def current_tenant_id() -> str:
    """Return the active tenant, or ``DEFAULT_TENANT_ID`` outside any scope."""
    tenant = _current_tenant_id.get()
    return DEFAULT_TENANT_ID if tenant is None else tenant


def single_tenant_id() -> str:
    """The active tenant, refusing to guess one while reading across tenants."""
    if all_tenants_active():
        raise TenantRequiredError("This needs one tenant, but the context spans all of them")
    return current_tenant_id()


def bind_platform() -> None:
    """An empty RLS setting matches no tenant, including default."""
    _current_tenant_id.set("")
    _all_tenants.set(False)


def all_tenants_active() -> bool:
    """Whether reads in the current context bypass the tenant filter."""
    return _all_tenants.get()


@contextmanager
def tenant_scope(tenant_id: str) -> Iterator[str]:
    """Run the enclosed block in ``tenant_id``; scopes nest and restore on exit."""
    token = _current_tenant_id.set(validate_tenant_id(tenant_id))
    all_token = _all_tenants.set(False)
    try:
        yield tenant_id
    finally:
        _all_tenants.reset(all_token)
        _current_tenant_id.reset(token)


@contextmanager
def all_tenants_scope() -> Iterator[None]:
    """Let reads in the enclosed block see every tenant."""
    token = _all_tenants.set(True)
    try:
        yield
    finally:
        _all_tenants.reset(token)


def bind_tenant(tenant_id: str) -> None:
    """Set the tenant for the rest of the current task, without restoring it.

    Only for task entry points that own their context: an HTTP request task or
    an agent run started with ``asyncio.create_task``. Everything the task
    awaits, and every thread started through ``asyncio.to_thread``, inherits it.
    """
    _current_tenant_id.set(validate_tenant_id(tenant_id))
    _all_tenants.set(False)


def bind_all_tenants() -> None:
    """Like ``bind_tenant`` for trusted services that read every tenant."""
    _all_tenants.set(True)
