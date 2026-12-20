"""Groups and accounts that come from the sign-in provider.

A tenant can have a rule for who gets an account at their first sign-in, and a
group can be linked to a group of the provider.

The downgrade keeps the accounts and memberships, but nothing checks them
against the provider any more: they are then like those made by an admin.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0015_login_groups"
down_revision = "0014_groups"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("join_rule", postgresql.JSONB(), nullable=True))
    op.add_column(
        "users",
        sa.Column(
            "joined_automatically", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
    )
    op.add_column("user_groups", sa.Column("login_group", sa.Text(), nullable=True))
    op.create_index(
        "uq_user_groups_login_group", "user_groups", ["tenant_id", "login_group"], unique=True
    )


def downgrade() -> None:
    op.drop_index("uq_user_groups_login_group", table_name="user_groups")
    op.drop_column("user_groups", "login_group")
    op.drop_column("users", "joined_automatically")
    op.drop_column("tenants", "join_rule")
