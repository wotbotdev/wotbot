"""Remember which signed-in user a chat thread belongs to."""

import sqlalchemy as sa
from alembic import op

revision = "0022_thread_owner"
down_revision = "0021_login_attempts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("threads", sa.Column("owner_user_id", sa.String()))
    op.create_index("ix_threads_owner_user_id", "threads", ["owner_user_id"])
    op.create_foreign_key(
        "fk_threads_owner_user_id",
        "threads",
        "users",
        ["owner_user_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_threads_owner_user_id", "threads", type_="foreignkey")
    op.drop_index("ix_threads_owner_user_id", table_name="threads")
    op.drop_column("threads", "owner_user_id")
