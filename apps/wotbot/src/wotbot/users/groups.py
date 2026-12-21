"""Groups of people in a tenant, with whom Things are shared (``catalog.sharing``).

Postgres decides by these rows who sees a Thing, so it also guards them: only
whoever manages Things may change them, and everyone else sees just the
memberships of their own (migration ``0014_groups``).

A group may be linked to a group of the sign-in provider (``login_group``). It
then has exactly the members whom the provider last reported in that group, and
admins cannot change them by hand.

Members may be admins of their group. They manage the Things that belong to it
(``Thing.group_id``), but neither the group nor who is in it. They are chosen by
hand or, in a linked group, by another group of the provider
(``admin_login_group``), whose people are then members as well.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Text,
    UniqueConstraint,
    delete,
    exists,
    func,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from wotbot.core.orm import Base
from wotbot.core.time import utc_now
from wotbot.tenants.context import all_tenants_scope
from wotbot.tenants.orm import TenantScoped
from wotbot.users.claims import is_in_group, login_group_name
from wotbot.users.models import UserAccount

MAX_NAME_LENGTH = 128


class UserGroup(TenantScoped, Base):
    __tablename__ = "user_groups"
    __table_args__ = (
        # Target of tenant-consistent foreign keys (members and shares).
        UniqueConstraint("tenant_id", "id", name="uq_user_groups_tenant_id_id"),
        Index("uq_user_groups_name", "tenant_id", text("lower(name)"), unique=True),
        Index("uq_user_groups_login_group", "tenant_id", "login_group", unique=True),
        # The provider names the admins only of groups whose members it names.
        CheckConstraint(
            "admin_login_group IS NULL OR login_group IS NOT NULL",
            name="ck_user_groups_admin_login_group",
        ),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    # The provider's group whose members these are; None if filled by hand.
    login_group: Mapped[str | None] = mapped_column(Text)
    # The provider's group whose people administer it; None if chosen by hand.
    admin_login_group: Mapped[str | None] = mapped_column(Text)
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
    # Manages the Things that belong to the group.
    is_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class GroupConflictError(ValueError):
    """Another group of this tenant already has this name or login group."""


@dataclass(frozen=True)
class GroupRecord:
    id: str
    name: str
    login_group: str | None
    admin_login_group: str | None
    created_at: datetime
    updated_at: datetime
    members: list[str] = field(default_factory=list)
    # Those of the members who administer the group.
    admins: list[str] = field(default_factory=list)


def _clean_name(name: str) -> str:
    name = " ".join(name.split())
    if not name or len(name) > MAX_NAME_LENGTH:
        raise ValueError(f"A group needs a name of at most {MAX_NAME_LENGTH} characters")
    return name


def _flush(session: Session, group: UserGroup) -> None:
    name, login_group = group.name, group.login_group
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        if "uq_user_groups_login_group" in str(exc.orig):
            message = f"Another group is already linked to the login group {login_group}"
        else:
            message = f"A group named {name} already exists"
        raise GroupConflictError(message) from exc


def list_groups(session: Session) -> list[GroupRecord]:
    members: dict[str, list[str]] = defaultdict(list)
    admins: dict[str, list[str]] = defaultdict(list)
    rows = session.execute(
        select(GroupMember.group_id, GroupMember.user_id, GroupMember.is_admin).order_by(
            GroupMember.user_id
        )
    )
    for group_id, user_id, is_admin in rows:
        members[group_id].append(user_id)
        if is_admin:
            admins[group_id].append(user_id)
    groups = session.scalars(select(UserGroup).order_by(func.lower(UserGroup.name)))
    return [
        GroupRecord(
            id=group.id,
            name=group.name,
            login_group=group.login_group,
            admin_login_group=group.admin_login_group,
            created_at=group.created_at,
            updated_at=group.updated_at,
            members=members[group.id],
            admins=admins[group.id],
        )
        for group in groups
    ]


def get_group(session: Session, group_id: str) -> UserGroup | None:
    return session.scalar(select(UserGroup).where(UserGroup.id == group_id))


def create_group(session: Session, *, name: str, login_group: str | None = None) -> UserGroup:
    now = utc_now()
    group = UserGroup(
        id=str(uuid.uuid4()),
        name=_clean_name(name),
        login_group=None if login_group is None else login_group_name(login_group),
        created_at=now,
        updated_at=now,
    )
    session.add(group)
    _flush(session, group)
    return group


def rename_group(session: Session, group: UserGroup, name: str) -> None:
    group.name = _clean_name(name)
    group.updated_at = utc_now()
    _flush(session, group)


def link_group(session: Session, group: UserGroup, login_group: str | None) -> None:
    """Fill a group from the login (from now on, as people sign in) or by hand again.

    A new link starts without members: whoever was added before may not be in the
    login group. Without a link, the members it has stay.
    """
    login_group = None if login_group is None else login_group_name(login_group)
    if login_group == group.login_group:
        return
    if login_group is not None:
        session.execute(delete(GroupMember).where(GroupMember.group_id == group.id))
    else:
        group.admin_login_group = None
    group.login_group = login_group
    group.updated_at = utc_now()
    _flush(session, group)


def link_group_admins(session: Session, group: UserGroup, login_group: str | None) -> None:
    """Take the admins of a linked group from the login, or choose them by hand again.

    As with its members: a new link starts without admins, and without a link
    those it has stay.
    """
    login_group = None if login_group is None else login_group_name(login_group)
    if login_group == group.admin_login_group:
        return
    if login_group is not None:
        if group.login_group is None:
            raise ValueError("Only a group with a login group can take its admins from the login")
        session.execute(
            update(GroupMember).where(GroupMember.group_id == group.id).values(is_admin=False)
        )
    group.admin_login_group = login_group
    group.updated_at = utc_now()
    _flush(session, group)


def empty_linked_groups(session: Session, tenant_id: str) -> None:
    """Forget what a sign-in provider said about a tenant's people."""
    linked = select(UserGroup.id).where(
        UserGroup.tenant_id == tenant_id, UserGroup.login_group.is_not(None)
    )
    with all_tenants_scope():
        session.execute(
            delete(GroupMember).where(
                GroupMember.tenant_id == tenant_id, GroupMember.group_id.in_(linked)
            )
        )


def sync_login_groups(session: Session, user_id: str, login_groups: Iterable[str]) -> None:
    """Put a user into exactly those linked groups that their login reports.

    Where the login also names the admins, the user is one exactly if it says so.
    """
    login_groups = list(login_groups)
    # Shared locks: no group is deleted or linked elsewhere until this commits.
    linked = session.scalars(
        select(UserGroup).where(UserGroup.login_group.is_not(None)).with_for_update(read=True)
    ).all()
    for group in linked:
        admins = group.admin_login_group
        is_admin = admins is not None and is_in_group(login_groups, admins)
        if not is_admin and not is_in_group(login_groups, group.login_group or ""):
            remove_member(session, group.id, user_id)
            continue
        add_member(session, group.id, user_id)
        if admins is not None:
            set_group_admin(session, group.id, user_id, is_admin)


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


def set_group_admin(session: Session, group_id: str, user_id: str, is_admin: bool) -> bool:
    """Make a member an admin of their group, or no longer. False if they are not in it."""
    changed = session.scalar(
        update(GroupMember)
        .where(GroupMember.group_id == group_id, GroupMember.user_id == user_id)
        .values(is_admin=is_admin)
        .returning(GroupMember.user_id)
    )
    return changed is not None


def administers_groups(session: Session, user_id: str) -> bool:
    """Whether a user is an admin of any group, before their tenant is entered."""
    with all_tenants_scope():
        return bool(
            session.scalar(
                select(exists().where(GroupMember.user_id == user_id, GroupMember.is_admin))
            )
        )


def administered_groups(session: Session, user_id: str | None) -> dict[str, str]:
    """The groups of the active tenant that a user administers: names by ID."""
    if not user_id:
        return {}
    rows = session.execute(
        select(UserGroup.id, UserGroup.name)
        .join(GroupMember, GroupMember.group_id == UserGroup.id)
        .where(GroupMember.user_id == user_id, GroupMember.is_admin)
        .order_by(func.lower(UserGroup.name))
    )
    return {group_id: name for group_id, name in rows}


def unknown_ids(session: Session, model: type[UserAccount | UserGroup], ids: set[str]) -> set[str]:
    """The IDs that name no user (or group) of the active tenant."""
    return ids - set(session.scalars(select(model.id).where(model.id.in_(ids)))) if ids else set()
