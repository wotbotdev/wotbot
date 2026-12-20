"""Thing IDs for services that work across tenants.

A Thing ID is unique within its tenant only: several tenants may register the
same device. The WoT runtime and the virtual servient serve all of them with one
credential, so WoTBot gives them an ID that names the tenant as well:

    urn:wotbot:thing:<tenant>:<Thing ID>

They treat it like any other ID. It keys their caches, credentials and
subscriptions, which are separate per tenant that way. Only requests of these
services are read like this (``catalog.addressing``), and what they return is
translated back (``clients.wot_runtime``), so no one else meets this form, except
in the names of graphs in the knowledge graph (``rdf.iris``).
"""

from __future__ import annotations

from typing import Any

from wotbot.tenants.context import (
    InvalidTenantIdError,
    single_tenant_id,
    validate_tenant_id,
)

INTERNAL_PREFIX = "urn:wotbot:thing:"


def internal_thing_id(thing_id: str, tenant_id: str | None = None) -> str:
    """The ID of a Thing (by default of the active tenant) across all tenants."""
    tenant = single_tenant_id() if tenant_id is None else tenant_id
    return f"{INTERNAL_PREFIX}{validate_tenant_id(tenant)}:{thing_id}"


def parse_internal_thing_id(value: str) -> tuple[str, str] | None:
    """The tenant and Thing ID in an internal ID, or None if it is not one."""
    if not value.startswith(INTERNAL_PREFIX):
        return None
    # Tenant IDs contain no colon, so whatever follows is the Thing's own ID.
    tenant_id, separator, thing_id = value.removeprefix(INTERNAL_PREFIX).partition(":")
    if not separator or not thing_id:
        return None
    try:
        return validate_tenant_id(tenant_id), thing_id
    except InvalidTenantIdError:
        return None


def plain_thing_id(value: Any) -> Any:
    """A Thing ID as its tenant knows it; anything but an internal ID as it is."""
    parsed = parse_internal_thing_id(value) if isinstance(value, str) else None
    return value if parsed is None else parsed[1]


def without_internal_ids(text: str, tenant_id: str | None = None) -> str:
    """Text of a service, such as an error, with the IDs its tenant knows."""
    tenant = single_tenant_id() if tenant_id is None else tenant_id
    return text.replace(f"{INTERNAL_PREFIX}{tenant}:", "")
