import hashlib
import secrets
import uuid
from dataclasses import replace
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from wotbot.api_keys.models import ApiKey, ApiKeyRecord, ApiKeyRow
from wotbot.core.scopes import VALID_SCOPES
from wotbot.core.time import utc_now
from wotbot.tenants.context import DEFAULT_TENANT_ID, current_tenant_id
from wotbot.users.models import UserAccount


def _validate_scopes(scopes: list[str]) -> None:
    invalid = set(scopes) - VALID_SCOPES
    if invalid:
        raise ValueError(f"Invalid scopes: {', '.join(sorted(invalid))}")


def generate_api_key() -> str:
    return "slc_" + secrets.token_urlsafe(32)


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _row_from_model(row: ApiKey) -> ApiKeyRow:
    return ApiKeyRow(
        id=row.id,
        key_prefix=row.key_prefix,
        key_hash=row.key_hash,
        name=row.name,
        scopes=list(row.scopes or []),
        user_id=row.user_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
        expires_at=row.expires_at,
        last_used_at=row.last_used_at,
        is_active=row.is_active,
        tenant_id=row.tenant_id,
        owner_user_id=row.owner_user_id,
    )


def _to_record(row: ApiKeyRow) -> ApiKeyRecord:
    return ApiKeyRecord(
        id=row.id,
        key_prefix=row.key_prefix,
        name=row.name,
        scopes=list(row.scopes or []),
        user_id=row.user_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
        expires_at=row.expires_at,
        last_used_at=row.last_used_at,
        is_active=row.is_active,
        tenant_id=row.tenant_id,
    )


def create_api_key(
    session: Session,
    user_id: str,
    name: str,
    scopes: list[str],
    expires_at: datetime | None = None,
    tenant_id: str | None = DEFAULT_TENANT_ID,
    commit: bool = True,
    owner_user_id: str | None = None,
) -> tuple[ApiKeyRecord, str]:
    _validate_scopes(scopes)
    if "platform:manage" in scopes:
        if scopes != ["platform:manage"] or tenant_id is not None:
            raise ValueError("Platform keys must have no tenant or execution scopes")
    elif tenant_id is None:
        raise ValueError("A tenant key requires a tenant")

    raw_key = generate_api_key()
    now = utc_now()
    row = ApiKey(
        id=str(uuid.uuid4()),
        key_prefix=raw_key[:12],
        key_hash=hash_api_key(raw_key),
        name=name,
        scopes=list(scopes),
        user_id=user_id,
        tenant_id=tenant_id,
        owner_user_id=owner_user_id,
        created_at=now,
        updated_at=now,
        expires_at=expires_at,
    )
    session.add(row)
    if commit:
        session.commit()
    else:
        session.flush()
    return _to_record(_row_from_model(row)), raw_key


def list_api_keys(session: Session) -> list[ApiKeyRecord]:
    """The active tenant's active keys, whoever created them.

    Keys outlive the access of their creators (integration keys from before
    tenants existed belong to no account), so a tenant's admins see them all.
    """
    rows = session.execute(
        select(ApiKey, UserAccount)
        .outerjoin(UserAccount, UserAccount.id == ApiKey.owner_user_id)
        .where(ApiKey.tenant_id == current_tenant_id(), ApiKey.is_active.is_(True))
        .order_by(ApiKey.created_at.desc())
    ).all()
    return [
        replace(
            _to_record(_row_from_model(row)),
            owner_email=owner.email,
            is_paused=owner.is_paused,
            pauses_at=owner.pauses_at,
        )
        if owner is not None
        else _to_record(_row_from_model(row))
        for row, owner in rows
    ]


def revoke_api_key(session: Session, key_id: str) -> bool:
    """Revoke a key of the active tenant (see ``list_api_keys``)."""
    row = session.scalar(
        select(ApiKey).where(
            ApiKey.id == key_id,
            ApiKey.tenant_id == current_tenant_id(),
            ApiKey.is_active.is_(True),
        )
    )
    if row is None:
        return False

    row.is_active = False
    row.updated_at = utc_now()
    session.commit()
    return True


def lookup_api_key_by_hash(
    session: Session,
    key_hash: str,
) -> ApiKeyRow | None:
    row = session.scalar(select(ApiKey).where(ApiKey.key_hash == key_hash))
    return _row_from_model(row) if row is not None else None


def touch_last_used(session: Session, row: ApiKeyRow) -> None:
    stored = session.get(ApiKey, row.id)
    if stored is None:
        return
    stored.last_used_at = utc_now()
    session.commit()


def ensure_init_admin_key(
    session: Session,
    raw_token: str,
    user_id: str,
) -> bool:
    """Create or refresh the platform management key for *raw_token*.

    Returns True if a new row was inserted, False if it was already present.
    """
    key_hash = hash_api_key(raw_token)
    scopes = ["platform:manage"]
    now = utc_now()
    row = session.scalar(select(ApiKey).where(ApiKey.key_hash == key_hash))
    if row is None:
        session.add(
            ApiKey(
                id=str(uuid.uuid4()),
                key_prefix=raw_token[:12],
                key_hash=key_hash,
                name="Init Admin Token",
                tenant_id=None,
                scopes=scopes,
                user_id=user_id,
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()
        return True

    row.tenant_id = None
    row.owner_user_id = None
    row.name = "Init Admin Token"
    row.scopes = scopes
    row.user_id = user_id
    row.is_active = True
    row.updated_at = now
    session.commit()
    return False
