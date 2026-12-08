"""Reserve branding settings (app name, logo, color) on each tenant.

Stored as one JSON object so later theme settings need no migration. The API
validates its shape; existing tenants start without branding.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0017_tenant_branding"
down_revision = "0016_tenant_threads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column("branding", postgresql.JSONB(), nullable=False, server_default="{}"),
    )


def downgrade() -> None:
    op.drop_column("tenants", "branding")
