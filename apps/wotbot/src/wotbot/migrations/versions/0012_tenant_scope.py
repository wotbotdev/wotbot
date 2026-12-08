"""Scope the Thing catalog and discovery sources to tenants.

Existing rows move to the ``default`` tenant, so a deployment without
``TENANTS_ENABLED`` keeps seeing exactly the data it had before.
"""

import sqlalchemy as sa
from alembic import op

revision = "0012_tenant_scope"
down_revision = "0011_panel_narrow_screenshot"
branch_labels = None
depends_on = None

_DEFAULT_TENANT_ID = "default"
_TABLES = ("things", "discovery_sources", "discovery_source_credentials")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column(
                "tenant_id",
                sa.Text(),
                nullable=False,
                server_default=_DEFAULT_TENANT_ID,
            ),
        )
        op.create_index(f"ix_{table}_tenant_id", table, ["tenant_id"])

    op.drop_constraint("uq_discovery_source_identity", "discovery_sources", type_="unique")
    op.create_unique_constraint(
        "uq_discovery_source_identity",
        "discovery_sources",
        ["tenant_id", "provider", "external_id"],
    )


def downgrade() -> None:
    connection = op.get_bind()
    for table in _TABLES:
        scoped_rows = connection.execute(
            sa.text(f"SELECT count(*) FROM {table} WHERE tenant_id <> :default"),
            {"default": _DEFAULT_TENANT_ID},
        ).scalar_one()
        if scoped_rows:
            raise RuntimeError(
                f"Refusing to downgrade: {table} has {scoped_rows} row(s) outside the "
                f"'{_DEFAULT_TENANT_ID}' tenant. Delete or move them first."
            )

    op.drop_constraint("uq_discovery_source_identity", "discovery_sources", type_="unique")
    op.create_unique_constraint(
        "uq_discovery_source_identity",
        "discovery_sources",
        ["provider", "external_id"],
    )
    for table in _TABLES:
        op.drop_index(f"ix_{table}_tenant_id", table_name=table)
        op.drop_column(table, "tenant_id")
