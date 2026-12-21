"""Persistence for the tenant registry."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from wotbot.api_keys.models import ApiKey
from wotbot.catalog.models import Thing
from wotbot.core.config import get_settings
from wotbot.core.time import utc_now
from wotbot.discovery.source_models import DiscoverySource
from wotbot.tenants.context import DEFAULT_TENANT_ID, all_tenants_scope, validate_tenant_id
from wotbot.tenants.models import Tenant, TenantRecord
from wotbot.tenants.policy import FEATURES, Feature, from_row
from wotbot.tenants.profiles import resolve, signature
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
        status=row.status,
        oidc_provider=row.oidc_provider,
        join_rule=row.join_rule,
        inference_profile=row.inference_profile,
        index_status=row.index_status,
        sync_pending=row.reconcile_id is not None,
        features={k: row.features.get(k, True) for k in FEATURES},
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
    features: Mapping[Feature, bool] | None = None,
    oidc_provider: str | None = None,
    join_rule: dict[str, str] | None = None,
    inference_profile: str | None = None,
) -> TenantRecord:
    now = utc_now()
    row = Tenant(
        id=validate_tenant_id(tenant_id),
        title=title,
        description=description,
        prompt_extra=prompt_extra,
        branding=branding or {},
        features={str(k): v for k, v in (features or {}).items()},
        oidc_provider=oidc_provider,
        join_rule=join_rule,
        inference_profile=inference_profile,
        embedding_signature=signature(resolve(get_settings(), inference_profile)),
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
    status: str | None = None,
    features: Mapping[Feature, bool] | None = None,
    oidc_provider: str | None = None,
    inference_profile: str | None = None,
    assign_profile: bool = False,
    join_rule: dict[str, str] | None = None,
    assign_join_rule: bool = False,
) -> TenantRecord | None:
    """Change the given fields; returns None when the tenant does not exist.

    ``branding`` replaces the stored branding as a whole.
    """
    # FOR NO KEY UPDATE serializes policy edits but permits the FK key-share
    # locks taken by a worker that is already holding a job row.
    row = session.get(Tenant, tenant_id, with_for_update={"key_share": True})
    if row is None:
        return None
    prior = from_row(row)
    if oidc_provider and row.oidc_provider != oidc_provider:
        from wotbot.users.groups import empty_linked_groups
        from wotbot.users.models import LoginAttempt, UserSession

        row.oidc_provider = oidc_provider
        for model in (LoginAttempt, UserSession):
            session.execute(delete(model).where(model.tenant_id == tenant_id))
        # The groups of another provider may have the same names. They fill
        # again as people sign in.
        empty_linked_groups(session, tenant_id)
    if assign_join_rule:
        row.join_rule = join_rule
    if status is not None:
        if status == "suspended" and tenant_id == DEFAULT_TENANT_ID:
            raise ValueError("The default tenant cannot be suspended")
        if row.status == "suspended" and status == "active":
            row.index_status = "pending"
        row.status = status
    if features is not None:
        merged = dict(row.features)
        merged.update(features.items())
        row.features = merged
    # A pause invalidates work already queued in Redis, including tasks that
    # will only reach a worker after access has been restored.
    from wotbot.jobs.db import JobRecord

    after = from_row(row)
    changes = [
        feature
        for feature in ("automation", "code_execution", "virtual_things")
        if prior.allows(feature) != after.allows(feature)
    ]
    if changes or prior.status != after.status:
        # Keep the intent to update Redis and runtime subscriptions in the
        # same transaction as the policy. Only this revision can acknowledge it.
        row.reconcile_id = str(uuid4())
    if changes:
        statement = update(JobRecord).where(JobRecord.tenant_id == tenant_id)
        if "automation" not in changes:
            conditions = []
            if "code_execution" in changes:
                conditions.append(JobRecord.action_kind == "analysis")
            if "virtual_things" in changes:
                conditions.append(JobRecord.output_kind == "structured_record")
            statement = statement.where(or_(*conditions))
        with all_tenants_scope():
            session.execute(statement.values(queue_revision=JobRecord.queue_revision + 1))
    if assign_profile:
        config = get_settings()
        previous = row.embedding_signature or signature(resolve(config, row.inference_profile))
        row.embedding_signature = signature(resolve(config, inference_profile))
        if previous != row.embedding_signature:
            row.index_status = "pending"
        row.inference_profile = inference_profile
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
            query = select(func.count()).select_from(model).where(model.tenant_id == tenant_id)
            if model is ApiKey:
                query = query.where(ApiKey.is_active.is_(True))
            count = session.scalar(query)
            if count:
                counts[label] = int(count)
    return counts


def delete_tenant(session: Session, tenant_id: str, *, cleanup=None) -> bool:
    """Delete an empty tenant. Returns False when it does not exist."""
    if tenant_id == DEFAULT_TENANT_ID:
        raise ValueError("The default tenant cannot be deleted")
    row = session.get(Tenant, tenant_id, with_for_update=True)
    if row is None:
        return False
    dependents = _dependents(session, tenant_id)
    if dependents:
        summary = ", ".join(f"{count} {label}" for label, count in dependents.items())
        raise TenantNotEmptyError(f"Tenant '{tenant_id}' still owns {summary}")
    # Chats are private: nobody else can delete them, and those of deleted
    # users belong to nobody. They go with the tenant, so a later tenant of the
    # same ID never sees them.
    from wotbot.agent_api.models import AgentArtifactRecord
    from wotbot.auth.run_tokens import RunToken
    from wotbot.panels.models import PanelData, PanelValidationReport
    from wotbot.search.models import SearchIndexChunk
    from wotbot.threads.models import Thread
    from wotbot.users.groups import UserGroup

    with all_tenants_scope():
        for model in (PanelData, PanelValidationReport, SearchIndexChunk):
            session.execute(delete(model).where(model.tenant_id == tenant_id))
        ids = list(session.scalars(select(Thread.id).where(Thread.tenant_id == tenant_id)))
        if cleanup and ids:
            cleanup(ids)
        keys = select(ApiKey.id).where(ApiKey.tenant_id == tenant_id, ApiKey.is_active.is_(False))
        session.execute(delete(AgentArtifactRecord).where(AgentArtifactRecord.owner.in_(keys)))
        session.execute(delete(RunToken).where(RunToken.tenant_id == tenant_id))
        session.execute(delete(ApiKey).where(ApiKey.id.in_(keys)))
        session.execute(delete(Thread).where(Thread.tenant_id == tenant_id))
        # Empty by now: a tenant with users is not deleted.
        session.execute(delete(UserGroup).where(UserGroup.tenant_id == tenant_id))
    from wotbot.users.models import LoginAttempt

    session.execute(delete(LoginAttempt).where(LoginAttempt.tenant_id == tenant_id))
    session.delete(row)
    session.flush()
    return True
