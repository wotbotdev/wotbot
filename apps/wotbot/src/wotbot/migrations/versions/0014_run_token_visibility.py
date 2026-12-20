"""Keep manager visibility separate from sandbox device operations."""

import sqlalchemy as sa
from alembic import op

revision = "0014_run_token_visibility"
down_revision = "0013_things_per_tenant"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "run_tokens",
        sa.Column("thing_manager", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("run_tokens", "thing_manager")
