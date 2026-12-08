"""Remember which tenant each chat thread belongs to.

Existing threads belong to the ``default`` tenant. Only the chat history
list filters on this column.
"""

import sqlalchemy as sa
from alembic import op

revision = "0016_tenant_threads"
down_revision = "0015_tenant_prompt"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "threads",
        sa.Column("tenant_id", sa.String(), nullable=False, server_default="default"),
    )
    op.create_index("ix_threads_tenant_id", "threads", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_threads_tenant_id", table_name="threads")
    op.drop_column("threads", "tenant_id")
