"""Let several tenants have a Thing with the same ID.

Thing IDs were unique across the installation. A second tenant with the same
device could not register it, and learned from the refusal that someone else
had. Things, virtual Things, record Things and search entries are now keyed by
tenant and ID. What refers to them names the tenant as well, as do the two
policies that look from one of these tables into another.

Nothing is lost on the way back unless two tenants share an ID by then. The
downgrade refuses that and names the IDs.
"""

import sqlalchemy as sa
from alembic import op

revision = "0013_things_per_tenant"
down_revision = "0012_multi_tenancy"
branch_labels = None
depends_on = None

# Table and the column that identifies a row within its tenant.
_KEYS = (
    ("things", "id"),
    ("virtual_things", "id"),
    ("virtual_record_things", "id"),
    ("search_index_chunks", "chunk_id"),
)
# (table, constraint, columns besides the tenant)
_UNIQUE = (
    ("thing_credentials", "uq_thing_security", ["thing_id", "security_name"]),
    (
        "virtual_thing_bindings",
        "uq_virtual_thing_binding_affordance",
        ["thing_id", "affordance_type", "affordance_name"],
    ),
    ("virtual_records", "uq_virtual_records_run", ["thing_id", "source_run_id"]),
)
# (table, its Things, constraint before, constraint after)
_REFERENCES = (
    (
        "virtual_thing_bindings",
        "virtual_things",
        "virtual_thing_bindings_thing_id_fkey",
        "fk_virtual_thing_bindings_thing",
    ),
    (
        "virtual_records",
        "virtual_record_things",
        "virtual_records_thing_id_fkey",
        "fk_virtual_records_thing",
    ),
)

_ALL = (
    "(current_setting('wotbot.thing_access', true) = 'all' "
    "OR current_setting('wotbot.all_tenants', true) = 'on')"
)


def _set_policies(*, share_tenant: str, chunk_tenant: str) -> None:
    op.execute(
        f"ALTER POLICY thing_sharing ON things USING ({_ALL} OR EXISTS ("
        f"SELECT 1 FROM thing_shares AS share WHERE {share_tenant}share.thing_id = things.id "
        "AND (share.user_id IS NULL "
        "OR share.user_id = current_setting('wotbot.user_id', true))))"
    )
    op.execute(
        f"ALTER POLICY thing_sharing ON search_index_chunks USING ({_ALL} OR EXISTS ("
        f"SELECT 1 FROM things WHERE {chunk_tenant}things.id = search_index_chunks.thing_id))"
    )


def _share_reference() -> None:
    op.create_foreign_key(
        "fk_thing_shares_thing",
        "thing_shares",
        "things",
        ["tenant_id", "thing_id"],
        ["tenant_id", "id"],
        ondelete="CASCADE",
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
    op.drop_constraint("fk_thing_shares_thing", "thing_shares", type_="foreignkey")
    for table, _things, before, _after in _REFERENCES:
        op.drop_constraint(before, table, type_="foreignkey")

    # The new primary key takes over from this one.
    op.drop_constraint("uq_things_tenant_id_id", "things", type_="unique")
    for table, column in _KEYS:
        op.drop_constraint(f"{table}_pkey", table, type_="primary")
        op.create_primary_key(f"{table}_pkey", table, ["tenant_id", column])
    for table, name, columns in _UNIQUE:
        op.drop_constraint(name, table, type_="unique")
        op.create_unique_constraint(name, table, ["tenant_id", *columns])
    _replace_share_index(["tenant_id", "thing_id", "user_id"])

    _share_reference()
    for table, things, _before, after in _REFERENCES:
        op.create_foreign_key(
            after,
            table,
            things,
            ["tenant_id", "thing_id"],
            ["tenant_id", "id"],
            ondelete="CASCADE",
        )
    _set_policies(
        share_tenant="share.tenant_id = things.tenant_id AND ",
        chunk_tenant="things.tenant_id = search_index_chunks.tenant_id AND ",
    )


def _refuse_shared_ids() -> None:
    connection = op.get_bind()
    for table, column in _KEYS:
        shared = connection.scalars(
            sa.text(
                f"SELECT {column} FROM {table} GROUP BY {column} HAVING count(*) > 1 "
                f"ORDER BY {column} LIMIT 20"
            )
        ).all()
        if shared:
            raise RuntimeError(
                f"Refusing to downgrade: several tenants have the same IDs in {table}. "
                "The previous version allows each ID only once. Delete all but one of: "
                + ", ".join(shared)
            )


def downgrade() -> None:
    _refuse_shared_ids()
    _set_policies(share_tenant="", chunk_tenant="")
    op.drop_constraint("fk_thing_shares_thing", "thing_shares", type_="foreignkey")
    for table, _things, _before, after in _REFERENCES:
        op.drop_constraint(after, table, type_="foreignkey")

    _replace_share_index(["thing_id", "user_id"])
    for table, name, columns in _UNIQUE:
        op.drop_constraint(name, table, type_="unique")
        op.create_unique_constraint(name, table, columns)
    for table, column in _KEYS:
        op.drop_constraint(f"{table}_pkey", table, type_="primary")
        op.create_primary_key(f"{table}_pkey", table, [column])
    op.create_unique_constraint("uq_things_tenant_id_id", "things", ["tenant_id", "id"])

    _share_reference()
    for table, things, before, _after in _REFERENCES:
        op.create_foreign_key(before, table, things, ["thing_id"], ["id"], ondelete="CASCADE")
