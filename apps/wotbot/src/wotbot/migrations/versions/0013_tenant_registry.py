"""Add the tenant registry and bind every API key to one tenant.

Existing keys, including the init admin key, belong to the ``default``
tenant, so behavior is unchanged until other tenants are created.
"""

import sqlalchemy as sa
from alembic import op

revision = "0013_tenant_registry"
down_revision = "0012_tenant_scope"
branch_labels = None
depends_on = None

_DEFAULT_TENANT_ID = "default"


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.execute(
        sa.text("INSERT INTO tenants (id, title) VALUES (:id, 'Default')").bindparams(
            id=_DEFAULT_TENANT_ID
        )
    )

    op.add_column(
        "api_keys",
        sa.Column(
            "tenant_id",
            sa.Text(),
            nullable=False,
            server_default=_DEFAULT_TENANT_ID,
        ),
    )
    op.create_index("ix_api_keys_tenant_id", "api_keys", ["tenant_id"])
    op.create_foreign_key(
        "fk_api_keys_tenant_id",
        "api_keys",
        "tenants",
        ["tenant_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    connection = op.get_bind()
    other_tenants = connection.execute(
        sa.text("SELECT count(*) FROM tenants WHERE id <> :default"),
        {"default": _DEFAULT_TENANT_ID},
    ).scalar_one()
    if other_tenants:
        raise RuntimeError(
            f"Refusing to downgrade: {other_tenants} tenant(s) besides "
            f"'{_DEFAULT_TENANT_ID}' exist. Delete them first."
        )

    op.drop_constraint("fk_api_keys_tenant_id", "api_keys", type_="foreignkey")
    op.drop_index("ix_api_keys_tenant_id", table_name="api_keys")
    op.drop_column("api_keys", "tenant_id")
    op.drop_table("tenants")
