"""Groups of people with whom Things can be shared.

A share without a user meant "everyone in the tenant". It now also has to be
without a group, so a version from before this migration would show Things
shared with a group to everyone. Do not run both at once.

For the same reason the downgrade refuses while groups exist.
"""

import sqlalchemy as sa
from alembic import op

revision = "0015_groups"
down_revision = "0014_run_token_visibility"
branch_labels = None
depends_on = None

_TABLES = ("user_groups", "group_members")

_TENANT_RULE = (
    "tenant_id = current_setting('wotbot.tenant_id', true) "
    "OR current_setting('wotbot.all_tenants', true) = 'on'"
)
_ALL = (
    "(current_setting('wotbot.thing_access', true) = 'all' "
    "OR current_setting('wotbot.all_tenants', true) = 'on')"
)
_CALLER = "current_setting('wotbot.user_id', true)"

# (table, policy, command, USING, WITH CHECK)
_POLICIES = (
    ("user_groups", "group_management", "ALL", _ALL, _ALL),
    # The policies on shares look up the caller's groups as the caller.
    ("group_members", "group_management", "ALL", f"{_ALL} OR user_id = {_CALLER}", _ALL),
    ("group_members", "group_management_delete", "DELETE", _ALL, None),
)


def _concerns_caller(share: str, *, groups: bool) -> str:
    if not groups:
        return f"{share}user_id IS NULL OR {share}user_id = {_CALLER}"
    return (
        f"({share}user_id IS NULL AND {share}group_id IS NULL) OR {share}user_id = {_CALLER} "
        f"OR {share}group_id IN (SELECT member.group_id FROM group_members AS member "
        f"WHERE member.user_id = {_CALLER})"
    )


def _set_share_policies(*, groups: bool) -> None:
    op.execute(
        f"ALTER POLICY thing_sharing ON things USING ({_ALL} OR EXISTS ("
        "SELECT 1 FROM thing_shares AS share WHERE share.tenant_id = things.tenant_id "
        f"AND share.thing_id = things.id AND ({_concerns_caller('share.', groups=groups)})))"
    )
    op.execute(
        "ALTER POLICY thing_sharing ON thing_shares "
        f"USING ({_ALL} OR {_concerns_caller('', groups=groups)})"
    )


def _for_app_role(statement: str) -> None:
    """Run a statement with the role of the existing policies in place of ``%I``.

    The database may have been restored under another name than the role's.
    """
    quoted = statement.replace("'", "''")
    op.execute(
        f"""
        DO $$
        DECLARE app_role name;
        BEGIN
            SELECT role.rolname INTO STRICT app_role FROM pg_policy AS policy
            JOIN pg_roles AS role ON role.oid = ANY (policy.polroles)
            WHERE policy.polrelid = to_regclass('things')
                AND policy.polname = 'tenant_isolation';
            EXECUTE format('{quoted}', app_role);
        END
        $$
        """
    )


def _timestamp(name: str) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


def _tenant_id(table: str) -> sa.Column:
    return sa.Column(
        "tenant_id",
        sa.Text(),
        sa.ForeignKey("tenants.id", ondelete="RESTRICT", name=f"fk_{table}_tenant_id"),
        nullable=False,
        server_default="default",
    )


def _replace_share_index(columns: list[str]) -> None:
    op.drop_index("uq_thing_shares_grantee", table_name="thing_shares")
    op.create_index(
        "uq_thing_shares_grantee",
        "thing_shares",
        columns,
        unique=True,
        postgresql_nulls_not_distinct=True,
    )


def upgrade() -> None:
    op.create_table(
        "user_groups",
        sa.Column("id", sa.Text(), primary_key=True),
        _tenant_id("user_groups"),
        sa.Column("name", sa.Text(), nullable=False),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_user_groups_tenant_id_id"),
    )
    op.create_index(
        "uq_user_groups_name", "user_groups", ["tenant_id", sa.text("lower(name)")], unique=True
    )
    op.create_table(
        "group_members",
        sa.Column("group_id", sa.Text(), primary_key=True),
        sa.Column("user_id", sa.Text(), primary_key=True),
        _tenant_id("group_members"),
        _timestamp("created_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "group_id"],
            ["user_groups.tenant_id", "user_groups.id"],
            ondelete="CASCADE",
            name="fk_group_members_group",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_group_members_user",
        ),
    )
    op.create_index("ix_group_members_user_id", "group_members", ["user_id"])
    for table in _TABLES:
        op.create_index(f"ix_{table}_tenant_id", table, ["tenant_id"])
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        _for_app_role(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO %I")
        _for_app_role(
            f"CREATE POLICY tenant_isolation ON {table} TO %I "
            f"USING ({_TENANT_RULE}) WITH CHECK ({_TENANT_RULE})"
        )
    for table, name, command, using, check in _POLICIES:
        statement = (
            f"CREATE POLICY {name} ON {table} AS RESTRICTIVE FOR {command} TO %I USING ({using})"
        )
        _for_app_role(statement if check is None else f"{statement} WITH CHECK ({check})")

    op.add_column("thing_shares", sa.Column("group_id", sa.Text(), nullable=True))
    op.create_check_constraint(
        "ck_thing_shares_grantee", "thing_shares", "user_id IS NULL OR group_id IS NULL"
    )
    # With the group, not SET NULL: that would share its Things with everyone.
    op.create_foreign_key(
        "fk_thing_shares_group",
        "thing_shares",
        "user_groups",
        ["tenant_id", "group_id"],
        ["tenant_id", "id"],
        ondelete="CASCADE",
    )
    _replace_share_index(["tenant_id", "thing_id", "user_id", "group_id"])
    _set_share_policies(groups=True)


def downgrade() -> None:
    groups = (
        op.get_bind()
        .execute(sa.text("SELECT tenant_id, name FROM user_groups ORDER BY 1, 2 LIMIT 20"))
        .all()
    )
    if groups:
        raise RuntimeError(
            "Refusing to downgrade: the previous version has no groups and would show "
            "what is shared with them to everyone. Delete these groups first: "
            + ", ".join(f"{name} ({tenant})" for tenant, name in groups)
        )
    _set_share_policies(groups=False)
    _replace_share_index(["tenant_id", "thing_id", "user_id"])
    op.drop_constraint("fk_thing_shares_group", "thing_shares", type_="foreignkey")
    op.drop_constraint("ck_thing_shares_grantee", "thing_shares", type_="check")
    op.drop_column("thing_shares", "group_id")
    for table in reversed(_TABLES):
        op.drop_table(table)
