"""Short-lived tokens with which code the agent runs reaches devices.

See ``wotbot.auth.run_tokens``. Not tenant-scoped: resolved before a tenant is
known, like sessions and API keys.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0025_run_tokens"
down_revision = "0024_job_owner"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "run_tokens",
        sa.Column("token_hash", sa.Text(), primary_key=True),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("scopes", postgresql.JSONB(), nullable=False),
        sa.Column("user_id", sa.Text()),
        sa.Column("api_key_id", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("run_tokens")
