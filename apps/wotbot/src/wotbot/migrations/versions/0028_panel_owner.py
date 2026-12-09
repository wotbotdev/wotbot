"""Remember who made a panel: it is private to them and to admins.

Existing panels take the owner of the chat or agent API conversation they came
from. The rest (made without sign-in, or in the panel editor) stay without an
owner: only people who manage Things see them.
"""

import sqlalchemy as sa
from alembic import op

revision = "0028_panel_owner"
down_revision = "0027_things_operate"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("panels", sa.Column("owner_user_id", sa.Text()))
    op.add_column("panels", sa.Column("owner_api_key_id", sa.Text()))
    op.create_index("idx_panels_owner_user", "panels", ["owner_user_id"])
    op.execute(
        "UPDATE panels AS panel "
        "SET owner_user_id = thread.owner_user_id, owner_api_key_id = thread.owner_api_key_id "
        "FROM threads AS thread WHERE thread.id = panel.source_thread_id"
    )


def downgrade() -> None:
    op.drop_index("idx_panels_owner_user", table_name="panels")
    op.drop_column("panels", "owner_api_key_id")
    op.drop_column("panels", "owner_user_id")
