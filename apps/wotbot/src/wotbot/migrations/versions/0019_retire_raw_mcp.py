"""Retire the raw MCP profile and its Thing subscriptions.

The raw profile let clients subscribe to Thing properties and events and poll
them, leased through ``agent_subscriptions``. That table goes. The WoT runtime
keeps subscriptions in memory, so the ones still open end with its next
restart.

Raw tasks and their ``mcp_raw`` threads stay until task retention removes them,
as before; nothing opens new ones.
"""

import sqlalchemy as sa
from alembic import op

revision = "0019_retire_raw_mcp"
down_revision = "0018_group_admins"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_table("agent_subscriptions")


def _for_app_role(statement: str) -> None:
    """Run a statement with the role of the existing policies in place of ``%I``.

    The database may have been restored under another name than the role's.
    """
    quoted = statement.replace("'", "''")
    op.execute(
        f"""
        DO $$
        DECLARE app_role name;
        BEGIN
            SELECT role.rolname INTO STRICT app_role FROM pg_policy AS policy
            JOIN pg_roles AS role ON role.oid = ANY (policy.polroles)
            WHERE policy.polrelid = to_regclass('things')
                AND policy.polname = 'tenant_isolation';
            EXECUTE format('{quoted}', app_role);
        END
        $$
        """
    )


def downgrade() -> None:
    op.create_table(
        "agent_subscriptions",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("owner", sa.Text(), nullable=False),
        sa.Column(
            "context_id",
            sa.String(),
            sa.ForeignKey("threads.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("runtime_id", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    for field in ("owner", "context_id", "expires_at"):
        op.create_index(f"ix_agent_subscriptions_{field}", "agent_subscriptions", [field])
    _for_app_role("GRANT SELECT, INSERT, UPDATE, DELETE ON agent_subscriptions TO %I")
