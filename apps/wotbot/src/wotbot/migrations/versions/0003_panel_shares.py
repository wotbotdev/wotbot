"""Share panels with people, groups or the whole tenant (``panels.access``)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003_panel_shares"
down_revision = "0002_login_claims_issued_at"
branch_labels = None
depends_on = None

_TENANT = (
    "tenant_id = current_setting('wotbot.tenant_id', true) "
    "OR current_setting('wotbot.all_tenants', true) = 'on'"
)


def upgrade() -> None:
    op.create_table(
        "panel_shares",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("panel_id", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Text()),
        sa.Column("group_id", sa.Text()),
        sa.Column("level", sa.Text(), nullable=False),
        sa.Column("capabilities", postgresql.JSONB()),
        sa.Column("created_by", sa.Text()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("level IN ('view', 'use')", name="ck_panel_shares_level"),
        sa.CheckConstraint("user_id IS NULL OR group_id IS NULL", name="ck_panel_shares_grantee"),
        sa.ForeignKeyConstraint(["panel_id"], ["panels.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], ondelete="RESTRICT", name="fk_panel_shares_tenant_id"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_panel_shares_user",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "group_id"],
            ["user_groups.tenant_id", "user_groups.id"],
            ondelete="CASCADE",
            name="fk_panel_shares_group",
        ),
    )
    op.create_index("ix_panel_shares_tenant_id", "panel_shares", ["tenant_id"])
    op.create_index(
        "uq_panel_shares_grantee",
        "panel_shares",
        ["panel_id", "user_id", "group_id"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    op.execute("ALTER TABLE panel_shares ENABLE ROW LEVEL SECURITY")
    # The role that the first migration created and every other policy names.
    op.execute(
        f"""
        DO $$
        DECLARE app_role name;
        BEGIN
            SELECT role.rolname INTO STRICT app_role
            FROM pg_policy AS policy JOIN pg_roles AS role ON role.oid = ANY (policy.polroles)
            WHERE policy.polrelid = to_regclass('panels') AND policy.polname = 'tenant_isolation';
            EXECUTE format($policy$
                CREATE POLICY tenant_isolation ON panel_shares TO %I
                USING ({_TENANT}) WITH CHECK ({_TENANT})
            $policy$, app_role);
            EXECUTE format(
                'GRANT SELECT, INSERT, UPDATE, DELETE ON panel_shares TO %I', app_role);
        END
        $$
        """
    )


def downgrade() -> None:
    op.drop_table("panel_shares")
