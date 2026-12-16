"""Tenant lifecycle, feature policy and inference profile assignment."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0013_tenant_policy"
down_revision = "0012_multi_tenancy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "jobs", sa.Column("queue_revision", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column(
        "tenants", sa.Column("status", sa.Text(), nullable=False, server_default="active")
    )
    op.create_check_constraint(
        "ck_tenant_status",
        "tenants",
        "status IN ('active', 'suspended') AND (id <> 'default' OR status = 'active')",
    )
    op.add_column("tenants", sa.Column("features", JSONB, nullable=False, server_default="{}"))
    op.add_column("tenants", sa.Column("inference_profile", sa.Text()))
    op.add_column("tenants", sa.Column("embedding_signature", sa.Text()))
    op.add_column(
        "tenants", sa.Column("index_status", sa.Text(), nullable=False, server_default="ready")
    )
    op.execute("""UPDATE threads AS t SET tenant_id = k.tenant_id FROM api_keys AS k
                 WHERE t.owner_api_key_id = k.id AND t.kind IN ('a2a','mcp_raw')
                 AND t.tenant_id <> k.tenant_id""")


def downgrade() -> None:
    op.drop_column("jobs", "queue_revision")
    op.drop_constraint("ck_tenant_status", "tenants", type_="check")
    for field in ("index_status", "embedding_signature", "inference_profile", "features", "status"):
        op.drop_column("tenants", field)
