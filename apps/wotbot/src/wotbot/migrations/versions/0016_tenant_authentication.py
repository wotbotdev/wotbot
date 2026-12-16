"""Scope identities and sign-in state to the selected OIDC provider."""

import sqlalchemy as sa
from alembic import op

from wotbot.core.config import get_settings

revision = "0016_tenant_authentication"
down_revision = "0015_platform_administration"
branch_labels = None
depends_on = None

_TRANSIENT = ("user_sessions", "login_attempts")


def upgrade() -> None:
    op.add_column("tenants", sa.Column("oidc_provider", sa.Text()))
    op.add_column("users", sa.Column("oidc_provider", sa.Text()))
    # Existing bindings always came from the legacy provider. Do not silently
    # transfer them to a new issuer on a simultaneous configuration change.
    op.execute("UPDATE users SET oidc_provider='legacy' WHERE oidc_subject IS NOT NULL")
    settings = get_settings()
    if settings.oidc_issuer and settings.oidc_client_id:
        op.execute("UPDATE tenants SET oidc_provider='legacy'")
    op.drop_constraint("users_email_key", "users", type_="unique")
    op.drop_constraint("uq_users_oidc_identity", "users", type_="unique")
    for suffix, cols in (("email", ["email"]), ("identity", ["oidc_issuer", "oidc_subject"])):
        op.create_unique_constraint("uq_users_tenant_" + suffix, "users", ["tenant_id", *cols])
        op.create_index(
            "uq_users_platform_" + suffix,
            "users",
            cols,
            unique=True,
            postgresql_where=sa.text("tenant_id IS NULL"),
        )
    for table in _TRANSIENT:
        op.execute(f"DELETE FROM {table}")
        op.add_column(table, sa.Column("tenant_id", sa.Text()))
        op.add_column(table, sa.Column("provider_id", sa.Text(), nullable=False))
        op.add_column(table, sa.Column("provider_version", sa.Text(), nullable=False))
    op.add_column("login_attempts", sa.Column("probe", sa.Boolean(), nullable=False))


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("""SELECT EXISTS(
        SELECT email FROM users GROUP BY email HAVING count(*) > 1
        UNION ALL SELECT oidc_subject FROM users WHERE oidc_subject IS NOT NULL
        GROUP BY oidc_issuer,oidc_subject HAVING count(*) > 1)""")
    ):
        raise RuntimeError("Tenant identities overlap. Restore the pre-upgrade backup.")
    for table in _TRANSIENT:
        op.execute(f"DELETE FROM {table}")
        for column in ("tenant_id", "provider_id", "provider_version"):
            op.drop_column(table, column)
    op.drop_column("login_attempts", "probe")
    for suffix in ("email", "identity"):
        op.drop_index("uq_users_platform_" + suffix, table_name="users")
        op.drop_constraint("uq_users_tenant_" + suffix, "users", type_="unique")
    op.create_unique_constraint("users_email_key", "users", ["email"])
    op.create_unique_constraint("uq_users_oidc_identity", "users", ["oidc_issuer", "oidc_subject"])
    op.drop_column("users", "oidc_provider")
    op.drop_column("tenants", "oidc_provider")
