"""Add users, their login sessions, and the owner of user-created API keys.

Users belong to one tenant and are protected by the same row-level security
policy as other tenant data. Sessions and API keys are looked up before a
tenant is known and stay outside it.
"""

import sqlalchemy as sa
from alembic import op

revision = "0020_users"
down_revision = "0019_tenant_row_security"
branch_labels = None
depends_on = None

_ROLE = "wotbot_app"
_RULE = (
    "tenant_id = current_setting('wotbot.tenant_id', true) "
    "OR current_setting('wotbot.all_tenants', true) = 'on'"
)


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Text(),
            sa.ForeignKey("tenants.id", ondelete="RESTRICT", name="fk_users_tenant_id"),
            nullable=False,
        ),
        sa.Column("email", sa.Text(), nullable=False, unique=True),
        sa.Column("display_name", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("oidc_issuer", sa.Text()),
        sa.Column("oidc_subject", sa.Text()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("last_login_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("role IN ('member', 'admin', 'platform_admin')", name="ck_users_role"),
        sa.UniqueConstraint("oidc_issuer", "oidc_subject", name="uq_users_oidc_identity"),
    )
    op.create_index("ix_users_tenant_id", "users", ["tenant_id"])
    op.execute("ALTER TABLE users ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON users TO {_ROLE} USING ({_RULE}) WITH CHECK ({_RULE})"
    )

    op.create_table(
        "user_sessions",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("token_hash", sa.Text(), nullable=False, unique=True),
        sa.Column(
            "user_id",
            sa.Text(),
            sa.ForeignKey("users.id", ondelete="CASCADE", name="fk_user_sessions_user_id"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])

    op.add_column("api_keys", sa.Column("owner_user_id", sa.Text()))
    op.create_index("ix_api_keys_owner_user_id", "api_keys", ["owner_user_id"])
    op.create_foreign_key(
        "fk_api_keys_owner_user_id",
        "api_keys",
        "users",
        ["owner_user_id"],
        ["id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint("fk_api_keys_owner_user_id", "api_keys", type_="foreignkey")
    op.drop_index("ix_api_keys_owner_user_id", table_name="api_keys")
    op.drop_column("api_keys", "owner_user_id")
    op.drop_index("ix_user_sessions_user_id", table_name="user_sessions")
    op.drop_table("user_sessions")
    op.drop_index("ix_users_tenant_id", table_name="users")
    op.drop_table("users")
