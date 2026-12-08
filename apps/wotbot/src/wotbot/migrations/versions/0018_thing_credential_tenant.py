"""Scope per-Thing credentials to tenants.

Each credential takes the tenant of the Thing it belongs to. Credentials whose
Thing no longer exists fall back to ``default``.
"""

import sqlalchemy as sa
from alembic import op

revision = "0018_thing_credential_tenant"
down_revision = "0017_tenant_branding"
branch_labels = None
depends_on = None

_DEFAULT_TENANT_ID = "default"


def upgrade() -> None:
    op.add_column(
        "thing_credentials",
        sa.Column("tenant_id", sa.Text(), nullable=False, server_default=_DEFAULT_TENANT_ID),
    )
    op.execute(
        "UPDATE thing_credentials AS credential SET tenant_id = thing.tenant_id "
        "FROM things AS thing WHERE thing.id = credential.thing_id"
    )
    op.create_index("ix_thing_credentials_tenant_id", "thing_credentials", ["tenant_id"])


def downgrade() -> None:
    scoped_rows = (
        op.get_bind()
        .execute(
            sa.text("SELECT count(*) FROM thing_credentials WHERE tenant_id <> :default"),
            {"default": _DEFAULT_TENANT_ID},
        )
        .scalar_one()
    )
    if scoped_rows:
        raise RuntimeError(
            f"Refusing to downgrade: thing_credentials has {scoped_rows} row(s) outside "
            f"the '{_DEFAULT_TENANT_ID}' tenant. Delete or move them first."
        )
    op.drop_index("ix_thing_credentials_tenant_id", table_name="thing_credentials")
    op.drop_column("thing_credentials", "tenant_id")
