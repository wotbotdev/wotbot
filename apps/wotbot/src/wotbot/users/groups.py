"""Groups of people in a tenant, with whom Things are shared (``catalog.sharing``).

Postgres decides by these rows who sees a Thing, so it also guards them: only
whoever manages Things may change them, and everyone else sees just the
memberships of their own (migration ``0014_groups``).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKeyConstraint,
    Index,
    Text,
    UniqueConstraint,
    delete,
    func,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from wotbot.core.orm import Base
from wotbot.core.time import utc_now
from wotbot.tenants.orm import TenantScoped
from wotbot.users.models import UserAccount

MAX_NAME_LENGTH = 128


class UserGroup(TenantScoped, Base):
    __tablename__ = "user_groups"
    __table_args__ = (
        # Target of tenant-consistent foreign keys (members and shares).
        UniqueConstraint("tenant_id", "id", name="uq_user_groups_tenant_id_id"),
        Index("uq_user_groups_name", "tenant_id", text("lower(name)"), unique=True),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class GroupMember(TenantScoped, Base):
    __tablename__ = "group_members"
    __table_args__ = (
        # Same tenant as the group and the user, and gone with either of them.
        ForeignKeyConstraint(
            ["tenant_id", "group_id"],
            ["user_groups.tenant_id", "user_groups.id"],
            ondelete="CASCADE",
            name="fk_group_members_group",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_group_members_user",
        ),
        # The policies look up the groups of one person.
        Index("ix_group_members_user_id", "user_id"),
    )

    group_id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[str] = mapped_column(Text, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class GroupConflictError(ValueError):
    """Another group of this tenant already has this name."""


@dataclass(frozen=True)
class GroupRecord:
    id: str
    name: str
    created_at: datetime
    updated_at: datetime
    members: list[str] = field(default_factory=list)


def _clean_name(name: str) -> str:
    name = " ".join(name.split())
    if not name or len(name) > MAX_NAME_LENGTH:
        raise ValueError(f"A group needs a name of at most {MAX_NAME_LENGTH} characters")
    return name


def _flush_name(session: Session, name: str) -> None:
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise GroupConflictError(f"A group named {name} already exists") from exc


def list_groups(session: Session) -> list[GroupRecord]:
    members: dict[str, list[str]] = defaultdict(list)
    rows = session.execute(
        select(GroupMember.group_id, GroupMember.user_id).order_by(GroupMember.user_id)
    )
    for group_id, user_id in rows:
        members[group_id].append(user_id)
    groups = session.scalars(select(UserGroup).order_by(func.lower(UserGroup.name)))
    return [
        GroupRecord(
            id=group.id,
            name=group.name,
            created_at=group.created_at,
            updated_at=group.updated_at,
            members=members[group.id],
        )
        for group in groups
    ]


def get_group(session: Session, group_id: str) -> UserGroup | None:
    return session.scalar(select(UserGroup).where(UserGroup.id == group_id))


def create_group(session: Session, *, name: str) -> UserGroup:
    now = utc_now()
    group = UserGroup(id=str(uuid.uuid4()), name=_clean_name(name), created_at=now, updated_at=now)
    session.add(group)
    _flush_name(session, group.name)
    return group


def rename_group(session: Session, group: UserGroup, name: str) -> None:
    name = _clean_name(name)
    group.name = name
    group.updated_at = utc_now()
    _flush_name(session, name)


def delete_group(session: Session, group_id: str) -> bool:
    """Delete a group; its memberships and shares go with it (foreign keys)."""
    removed = session.scalar(
        delete(UserGroup).where(UserGroup.id == group_id).returning(UserGroup.id)
    )
    return removed is not None


def add_member(session: Session, group_id: str, user_id: str) -> None:
    """Put a user of the same tenant into a group (again without effect)."""
    session.execute(
        insert(GroupMember)
        .values(group_id=group_id, user_id=user_id, created_at=utc_now())
        .on_conflict_do_nothing()
    )


def remove_member(session: Session, group_id: str, user_id: str) -> bool:
    removed = session.scalar(
        delete(GroupMember)
        .where(GroupMember.group_id == group_id, GroupMember.user_id == user_id)
        .returning(GroupMember.user_id)
    )
    return removed is not None


def unknown_ids(session: Session, model: type[UserAccount | UserGroup], ids: set[str]) -> set[str]:
    """The IDs that name no user (or group) of the active tenant."""
    return ids - set(session.scalars(select(model.id).where(model.id.in_(ids)))) if ids else set()
