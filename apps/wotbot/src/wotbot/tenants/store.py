"""Persistence for the tenant registry."""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from wotbot.api_keys.models import ApiKey
from wotbot.catalog.models import Thing
from wotbot.core.time import utc_now
from wotbot.discovery.source_models import DiscoverySource
from wotbot.tenants.context import DEFAULT_TENANT_ID, all_tenants_scope, validate_tenant_id
from wotbot.tenants.models import Tenant, TenantRecord
from wotbot.users.models import UserAccount


class TenantConflictError(RuntimeError):
    """Raised when a tenant with the same ID already exists."""


class TenantNotEmptyError(RuntimeError):
    """Raised when deleting a tenant that still owns keys or data."""


def to_record(row: Tenant) -> TenantRecord:
    return TenantRecord(
        id=row.id,
        title=row.title,
        description=row.description,
        created_at=row.created_at,
        updated_at=row.updated_at,
        prompt_extra=row.prompt_extra,
        branding=dict(row.branding or {}),
    )


def list_tenants(session: Session) -> list[TenantRecord]:
    rows = session.scalars(select(Tenant).order_by(Tenant.id)).all()
    return [to_record(row) for row in rows]


def get_tenant(session: Session, tenant_id: str) -> TenantRecord | None:
    row = session.get(Tenant, tenant_id)
    return to_record(row) if row is not None else None


def create_tenant(
    session: Session,
    *,
    tenant_id: str,
    title: str,
    description: str = "",
    prompt_extra: str = "",
    branding: dict[str, Any] | None = None,
) -> TenantRecord:
    now = utc_now()
    row = Tenant(
        id=validate_tenant_id(tenant_id),
        title=title,
        description=description,
        prompt_extra=prompt_extra,
        branding=branding or {},
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    try:
        session.flush()
    except IntegrityError as exc:
        raise TenantConflictError(f"Tenant '{tenant_id}' already exists") from exc
    return to_record(row)


def update_tenant(
    session: Session,
    tenant_id: str,
    *,
    title: str | None = None,
    description: str | None = None,
    prompt_extra: str | None = None,
    branding: dict[str, Any] | None = None,
) -> TenantRecord | None:
    """Change the given fields; returns None when the tenant does not exist.

    ``branding`` replaces the stored branding as a whole.
    """
    row = session.get(Tenant, tenant_id)
    if row is None:
        return None
    if title is not None:
        row.title = title
    if description is not None:
        row.description = description
    if prompt_extra is not None:
        row.prompt_extra = prompt_extra
    if branding is not None:
        row.branding = branding
    row.updated_at = utc_now()
    session.flush()
    return to_record(row)


def _dependents(session: Session, tenant_id: str) -> dict[str, int]:
    # What admins manage keeps a tenant from being deleted: its rows would
    # otherwise outlive it (jobs would even keep running) and pass to a new
    # tenant of the same ID. Rows that belong to these go with them. Chats are
    # deleted with the tenant instead (see delete_tenant).
    from wotbot.jobs.db import JobRecord
    from wotbot.panels.models import Panel
    from wotbot.virtual_things.db import VirtualThing

    counts: dict[str, int] = {}
    # The caller acts in another tenant (usually the default one).
    with all_tenants_scope():
        for label, model in (
            ("API keys", ApiKey),
            ("Things", Thing),
            ("virtual Things", VirtualThing),
            ("discovery sources", DiscoverySource),
            ("users", UserAccount),
            ("jobs", JobRecord),
            ("panels", Panel),
        ):
            count = session.scalar(
                select(func.count()).select_from(model).where(model.tenant_id == tenant_id)
            )
            if count:
                counts[label] = int(count)
    return counts


def delete_tenant(session: Session, tenant_id: str) -> bool:
    """Delete an empty tenant. Returns False when it does not exist."""
    if tenant_id == DEFAULT_TENANT_ID:
        raise ValueError("The default tenant cannot be deleted")
    row = session.get(Tenant, tenant_id)
    if row is None:
        return False
    dependents = _dependents(session, tenant_id)
    if dependents:
        summary = ", ".join(f"{count} {label}" for label, count in dependents.items())
        raise TenantNotEmptyError(f"Tenant '{tenant_id}' still owns {summary}")
    # Chats are private: nobody else can delete them, and those of deleted
    # users belong to nobody. They go with the tenant, so a later tenant of the
    # same ID never sees them.
    from wotbot.threads.models import Thread

    session.execute(delete(Thread).where(Thread.tenant_id == tenant_id))
    session.delete(row)
    session.flush()
    return True
