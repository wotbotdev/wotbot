"""Store use-case guidance for the agent on each tenant."""

import sqlalchemy as sa
from alembic import op

revision = "0015_tenant_prompt"
down_revision = "0014_tenant_search_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column("prompt_extra", sa.Text(), nullable=False, server_default=sa.text("''")),
    )


def downgrade() -> None:
    op.drop_column("tenants", "prompt_extra")
