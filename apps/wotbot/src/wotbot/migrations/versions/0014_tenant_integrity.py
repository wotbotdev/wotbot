"""Serialize tenant deletion with dependent inserts and persist pending policy work."""

import sqlalchemy as sa
from alembic import op

revision = "0014_tenant_integrity"
down_revision = "0013_tenant_policy"
branch_labels = None
depends_on = None

# Users and API keys acquired their constraints in 0012.
_TABLES = (
    "things",
    "discovery_sources",
    "discovery_source_credentials",
    "search_index_chunks",
    "thing_credentials",
    "thing_shares",
    "jobs",
    "job_runs",
    "job_run_events",
    "virtual_record_things",
    "virtual_records",
    "panels",
    "panel_versions",
    "panel_data",
    "panel_validation_reports",
    "virtual_things",
    "virtual_thing_bindings",
    "threads",
    "run_tokens",
)


def upgrade() -> None:
    op.add_column("tenants", sa.Column("reconcile_id", sa.Text()))
    for table in _TABLES:
        op.create_foreign_key(
            f"fk_{table}_tenant_id", table, "tenants", ["tenant_id"], ["id"], ondelete="RESTRICT"
        )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_constraint(f"fk_{table}_tenant_id", table, type_="foreignkey")
    op.drop_column("tenants", "reconcile_id")
