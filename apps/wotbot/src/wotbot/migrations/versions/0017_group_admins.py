"""Group admins, who manage the Things of their groups.

A Thing may belong to a group (``things.group_id``), and members of a group may
be its admins. They change, delete and share the Things of their group and manage
the credentials stored for them. Which Things are shared with a group is another
matter: seeing a Thing never makes anyone its manager.

The policies on shares and memberships have to look at Things and memberships
themselves, which Postgres refuses as endless recursion. They ask two functions
instead that run with the rights of the tables' owner and answer only whether the
current caller administers a group or a Thing.

Credentials now go with their Thing in the database. Any that were left without
one are deleted: nothing could use them, but the next Thing with that ID would.

The downgrade keeps all Things. Only the tenant's admins manage them then.
"""

import sqlalchemy as sa
from alembic import op

revision = "0017_group_admins"
down_revision = "0016_session_checks"
branch_labels = None
depends_on = None

_ALL = (
    "(current_setting('wotbot.thing_access', true) = 'all' "
    "OR current_setting('wotbot.all_tenants', true) = 'on')"
)
_CALLER = "current_setting('wotbot.user_id', true)"
# The caller has the right of group admins (a signed-in person, not their API key).
_AS_GROUP_ADMIN = "current_setting('wotbot.thing_access', true) = 'groups'"

_FUNCTIONS = {
    "wotbot_administers_group(of_tenant text, of_group text)": (
        "SELECT EXISTS (SELECT 1 FROM group_members AS member "
        "WHERE member.tenant_id = of_tenant AND member.group_id = of_group "
        f"AND member.user_id = {_CALLER} AND member.is_admin)"
    ),
    "wotbot_administers_thing(of_tenant text, of_thing text)": (
        "SELECT EXISTS (SELECT 1 FROM things AS thing JOIN group_members AS member "
        "ON member.tenant_id = thing.tenant_id AND member.group_id = thing.group_id "
        "WHERE thing.tenant_id = of_tenant AND thing.id = of_thing "
        f"AND member.user_id = {_CALLER} AND member.is_admin)"
    ),
}

_GROUPS_OF_CALLER = (
    f"SELECT member.group_id FROM group_members AS member WHERE member.user_id = {_CALLER}"
)
_FOR_CALLER = (
    f"(user_id IS NULL AND group_id IS NULL) OR user_id = {_CALLER} "
    f"OR group_id IN ({_GROUPS_OF_CALLER})"
)
_SHARED = (
    "EXISTS (SELECT 1 FROM thing_shares AS share WHERE share.tenant_id = things.tenant_id "
    "AND share.thing_id = things.id AND ((share.user_id IS NULL AND share.group_id IS NULL) "
    f"OR share.user_id = {_CALLER} OR share.group_id IN ({_GROUPS_OF_CALLER})))"
)
_OWN_THING = f"({_AS_GROUP_ADMIN} AND group_id IN ({_GROUPS_OF_CALLER} AND member.is_admin))"
_ITS_THING = f"({_AS_GROUP_ADMIN} AND wotbot_administers_thing(tenant_id, thing_id))"
# Group admins share with their groups and the people in them, not with others.
_OWN_PEOPLE = (
    "(wotbot_administers_group(tenant_id, group_id) OR EXISTS ("
    "SELECT 1 FROM group_members AS member WHERE member.user_id = thing_shares.user_id "
    "AND wotbot_administers_group(member.tenant_id, member.group_id)))"
)

# (table, policy) -> (USING, WITH CHECK) now, and before
_CHANGED = {
    ("things", "thing_sharing"): (
        (f"{_ALL} OR {_OWN_THING} OR {_SHARED}", f"{_ALL} OR {_OWN_THING}"),
        (f"{_ALL} OR {_SHARED}", _ALL),
    ),
    ("things", "thing_sharing_delete"): ((f"{_ALL} OR {_OWN_THING}", None), (_ALL, None)),
    ("thing_shares", "thing_sharing"): (
        (f"{_ALL} OR {_FOR_CALLER} OR {_ITS_THING}", f"{_ALL} OR ({_ITS_THING} AND {_OWN_PEOPLE})"),
        (f"{_ALL} OR {_FOR_CALLER}", _ALL),
    ),
    ("thing_shares", "thing_sharing_delete"): ((f"{_ALL} OR {_ITS_THING}", None), (_ALL, None)),
    ("thing_credentials", "thing_sharing"): (
        (f"{_ALL} OR {_ITS_THING}", f"{_ALL} OR {_ITS_THING}"),
        (_ALL, _ALL),
    ),
    ("user_groups", "group_management"): (
        (f"{_ALL} OR ({_AS_GROUP_ADMIN} AND wotbot_administers_group(tenant_id, id))", _ALL),
        (_ALL, _ALL),
    ),
    ("group_members", "group_management"): (
        (
            f"{_ALL} OR user_id = {_CALLER} "
            f"OR ({_AS_GROUP_ADMIN} AND wotbot_administers_group(tenant_id, group_id))",
            _ALL,
        ),
        (f"{_ALL} OR user_id = {_CALLER}", _ALL),
    ),
}

# Whoever sees a row could otherwise change it into one that they may write, such
# as a Thing shared with them into one of their own group.
_ADDED = (
    ("things", "thing_sharing_update", "UPDATE", f"{_ALL} OR {_OWN_THING}"),
    ("thing_shares", "thing_sharing_update", "UPDATE", f"{_ALL} OR {_ITS_THING}"),
    ("user_groups", "group_management_delete", "DELETE", _ALL),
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


def _set_policies(version: int) -> None:
    for (table, name), versions in _CHANGED.items():
        using, check = versions[version]
        statement = f"ALTER POLICY {name} ON {table} USING ({using})"
        op.execute(statement if check is None else f"{statement} WITH CHECK ({check})")


def upgrade() -> None:
    op.add_column(
        "group_members",
        sa.Column("is_admin", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column("user_groups", sa.Column("admin_login_group", sa.Text(), nullable=True))
    # The provider names the admins only of groups whose members it names.
    op.create_check_constraint(
        "ck_user_groups_admin_login_group",
        "user_groups",
        "admin_login_group IS NULL OR login_group IS NOT NULL",
    )

    op.add_column("things", sa.Column("group_id", sa.Text(), nullable=True))
    # Things outlive their group. They are then the tenant's admins' alone.
    op.create_foreign_key(
        "fk_things_group",
        "things",
        "user_groups",
        ["tenant_id", "group_id"],
        ["tenant_id", "id"],
        ondelete="SET NULL (group_id)",
    )
    op.create_index("ix_things_group_id", "things", ["tenant_id", "group_id"])

    op.execute(
        "DELETE FROM thing_credentials AS credential WHERE NOT EXISTS ("
        "SELECT 1 FROM things AS thing WHERE thing.tenant_id = credential.tenant_id "
        "AND thing.id = credential.thing_id)"
    )
    op.create_foreign_key(
        "fk_thing_credentials_thing",
        "thing_credentials",
        "things",
        ["tenant_id", "thing_id"],
        ["tenant_id", "id"],
        ondelete="CASCADE",
    )

    for signature, body in _FUNCTIONS.items():
        # With BEGIN ATOMIC the tables are looked up now. No search_path or
        # temporary table of a caller can put others in their place.
        op.execute(
            f"CREATE FUNCTION {signature} RETURNS boolean LANGUAGE sql STABLE STRICT "
            "SECURITY DEFINER SET search_path = pg_catalog, pg_temp "
            f"BEGIN ATOMIC {body}; END"
        )
        name = signature.partition("(")[0]
        op.execute(f"REVOKE ALL ON FUNCTION {name}(text, text) FROM PUBLIC")
        _for_app_role(f"GRANT EXECUTE ON FUNCTION {name}(text, text) TO %I")

    _set_policies(0)
    for table, name, command, using in _ADDED:
        _for_app_role(
            f"CREATE POLICY {name} ON {table} AS RESTRICTIVE FOR {command} TO %I USING ({using})"
        )


def downgrade() -> None:
    for table, name, _command, _using in _ADDED:
        op.execute(f"DROP POLICY {name} ON {table}")
    _set_policies(1)
    for signature in _FUNCTIONS:
        op.execute(f"DROP FUNCTION {signature.partition('(')[0]}(text, text)")
    op.drop_constraint("fk_thing_credentials_thing", "thing_credentials", type_="foreignkey")
    op.drop_index("ix_things_group_id", table_name="things")
    op.drop_constraint("fk_things_group", "things", type_="foreignkey")
    op.drop_column("things", "group_id")
    op.drop_constraint("ck_user_groups_admin_login_group", "user_groups", type_="check")
    op.drop_column("user_groups", "admin_login_group")
    op.drop_column("group_members", "is_admin")
