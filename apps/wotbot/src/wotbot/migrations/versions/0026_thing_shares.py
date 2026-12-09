"""Share Things with people of the tenant, and enforce it in the database.

See ``wotbot.catalog.sharing``. Whoever may change Things sees them all
(``wotbot.thing_access = 'all'``); everyone else sees only Things shared with
them (``wotbot.user_id``) or with the whole tenant. Restrictive policies add
this to the tenant policies on ``things`` and on the tables derived from it.
Only Thing managers write Things, shares and credentials, and only they see
credentials.

Existing Things are shared with their whole tenant to view, so nobody loses
sight of a Thing they could see before.
"""

import sqlalchemy as sa
from alembic import op

revision = "0026_thing_shares"
down_revision = "0025_run_tokens"
branch_labels = None
depends_on = None

_ROLE = "wotbot_app"
_TENANT_RULE = (
    "tenant_id = current_setting('wotbot.tenant_id', true) "
    "OR current_setting('wotbot.all_tenants', true) = 'on'"
)
# Every Thing: for Thing managers, and across all tenants (platform services).
_ALL = (
    "(current_setting('wotbot.thing_access', true) = 'all' "
    "OR current_setting('wotbot.all_tenants', true) = 'on')"
)
_FOR_CALLER = "user_id IS NULL OR user_id = current_setting('wotbot.user_id', true)"
_SHARED = (
    f"{_ALL} OR EXISTS (SELECT 1 FROM thing_shares AS share "
    "WHERE share.thing_id = things.id AND (share.user_id IS NULL "
    "OR share.user_id = current_setting('wotbot.user_id', true)))"
)
_THING_VISIBLE = (
    f"{_ALL} OR EXISTS (SELECT 1 FROM things WHERE things.id = search_index_chunks.thing_id)"
)

# (table, policy, command, USING, WITH CHECK)
_POLICIES = (
    # See shared Things; only managers add or change them...
    ("things", "thing_sharing", "ALL", _SHARED, _ALL),
    # ... or delete them.
    ("things", "thing_sharing_delete", "DELETE", _ALL, None),
    # People see the shares that concern them; only managers change shares.
    ("thing_shares", "thing_sharing", "ALL", f"{_ALL} OR {_FOR_CALLER}", _ALL),
    ("thing_shares", "thing_sharing_delete", "DELETE", _ALL, None),
    # Search finds only Things the caller sees.
    ("search_index_chunks", "thing_sharing", "SELECT", _THING_VISIBLE, None),
    # Using a Thing applies its credentials without showing them to anyone
    # but managers (and the WoT runtime, which reads across tenants).
    ("thing_credentials", "thing_sharing", "ALL", _ALL, _ALL),
)


def upgrade() -> None:
    op.create_unique_constraint("uq_things_tenant_id_id", "things", ["tenant_id", "id"])
    op.create_unique_constraint("uq_users_tenant_id_id", "users", ["tenant_id", "id"])
    op.create_table(
        "thing_shares",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.Text(), nullable=False, server_default="default"),
        sa.Column("thing_id", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Text()),
        sa.Column("level", sa.Text(), nullable=False),
        sa.Column("created_by", sa.Text()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("level IN ('view', 'use')", name="ck_thing_shares_level"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "thing_id"],
            ["things.tenant_id", "things.id"],
            ondelete="CASCADE",
            name="fk_thing_shares_thing",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_thing_shares_user",
        ),
    )
    op.create_index("ix_thing_shares_tenant_id", "thing_shares", ["tenant_id"])
    op.create_index(
        "uq_thing_shares_grantee",
        "thing_shares",
        ["thing_id", "user_id"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    op.execute(
        "INSERT INTO thing_shares (tenant_id, thing_id, user_id, level) "
        "SELECT tenant_id, id, NULL, 'view' FROM things"
    )

    op.execute("ALTER TABLE thing_shares ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON thing_shares TO {_ROLE} "
        f"USING ({_TENANT_RULE}) WITH CHECK ({_TENANT_RULE})"
    )
    for table, name, command, using, check in _POLICIES:
        statement = (
            f"CREATE POLICY {name} ON {table} AS RESTRICTIVE FOR {command} TO {_ROLE} "
            f"USING ({using})"
        )
        if check is not None:
            statement += f" WITH CHECK ({check})"
        op.execute(statement)


def downgrade() -> None:
    for table, name, *_ in _POLICIES:
        op.execute(f"DROP POLICY IF EXISTS {name} ON {table}")
    op.drop_table("thing_shares")
    op.drop_constraint("uq_users_tenant_id_id", "users", type_="unique")
    op.drop_constraint("uq_things_tenant_id_id", "things", type_="unique")
