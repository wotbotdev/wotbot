"""Separate platform identities from tenant membership and execution."""

import hashlib

import sqlalchemy as sa
from alembic import op

from wotbot.core.config import get_settings

revision = "0015_platform_administration"
down_revision = "0014_tenant_integrity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("users", "tenant_id", nullable=True)
    op.alter_column("api_keys", "tenant_id", nullable=True, server_default=None)
    op.execute("""DELETE FROM user_sessions WHERE user_id IN
        (SELECT id FROM users WHERE role='platform_admin')""")
    op.execute("""DELETE FROM thing_shares WHERE user_id IN
        (SELECT id FROM users WHERE role='platform_admin')""")
    op.execute("""UPDATE users SET tenant_id=NULL WHERE role='platform_admin'""")
    # Before 0012 the bootstrap key had only workspace scopes. Identify it
    # before checking job owners, using the same token as application startup.
    token = get_settings().INIT_ADMIN_TOKEN
    op.get_bind().execute(
        sa.text("""UPDATE api_keys SET tenant_id=NULL, scopes='["platform:manage"]'::jsonb
            WHERE scopes @> '["platform:manage"]'::jsonb OR key_hash = :bootstrap_hash"""),
        {"bootstrap_hash": hashlib.sha256(token.encode()).hexdigest() if token else None},
    )
    # Keys with an incompatible owner must never outlive a role change.
    op.execute("""UPDATE api_keys k SET is_active=false FROM users u
        WHERE u.id=k.owner_user_id AND u.tenant_id IS DISTINCT FROM k.tenant_id""")
    op.execute("""DELETE FROM run_tokens WHERE user_id IN
        (SELECT id FROM users WHERE tenant_id IS NULL) OR api_key_id IN
        (SELECT id FROM api_keys WHERE tenant_id IS NULL OR owner_user_id IN (SELECT id FROM users WHERE tenant_id IS NULL))""")
    op.add_column(
        "jobs",
        sa.Column("requires_reassignment", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_check_constraint(
        "ck_jobs_reassignment", "jobs", "NOT requires_reassignment OR NOT enabled"
    )
    op.execute("""UPDATE jobs j SET enabled=false, requires_reassignment=true,
        queue_revision=queue_revision+1, next_run_at=NULL,
        last_error='Owner lost tenant access. Reassign before enabling.'
        WHERE EXISTS (SELECT 1 FROM users u WHERE u.id=j.owner_user_id
          AND u.tenant_id IS DISTINCT FROM j.tenant_id)
        OR EXISTS (SELECT 1 FROM api_keys k WHERE k.id=j.owner_api_key_id
          AND (k.tenant_id IS DISTINCT FROM j.tenant_id OR k.owner_user_id IN (SELECT id FROM users WHERE tenant_id IS NULL)))""")
    op.create_check_constraint(
        "ck_users_membership", "users", "(role='platform_admin') = (tenant_id IS NULL)"
    )
    op.create_check_constraint(
        "ck_api_keys_context",
        "api_keys",
        """(tenant_id IS NULL AND scopes='["platform:manage"]'::jsonb)
        OR (tenant_id IS NOT NULL AND NOT (scopes @> '["platform:manage"]'::jsonb))""",
    )
    op.create_table(
        "platform_audit",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Text()),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("resource_id", sa.Text()),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
    )
    op.create_index("ix_platform_audit_created_at", "platform_audit", ["created_at"])
    op.execute("REVOKE ALL ON platform_audit FROM wotbot_app")
    op.execute("GRANT SELECT, INSERT ON platform_audit TO wotbot_app")


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT FROM platform_audit)")):
        raise RuntimeError("Export and clear platform audit history before downgrade")
    op.drop_table("platform_audit")
    op.drop_constraint("ck_jobs_reassignment", "jobs", type_="check")
    op.drop_column("jobs", "requires_reassignment")
    op.drop_constraint("ck_api_keys_context", "api_keys", type_="check")
    op.drop_constraint("ck_users_membership", "users", type_="check")
    for table in ("users", "api_keys"):
        op.execute(f"UPDATE {table} SET tenant_id='default' WHERE tenant_id IS NULL")
        op.alter_column(table, "tenant_id", nullable=False)
    op.alter_column("api_keys", "tenant_id", server_default="default")
