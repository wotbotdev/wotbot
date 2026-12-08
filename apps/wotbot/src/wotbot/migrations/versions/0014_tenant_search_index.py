"""Scope the semantic search index to tenants.

Existing chunks take the tenant of the Thing they index, so Things created
in other tenants since 0012 stay searchable only there. Chunks without a
matching Thing fall back to ``default``.
"""

import sqlalchemy as sa
from alembic import op

revision = "0014_tenant_search_index"
down_revision = "0013_tenant_registry"
branch_labels = None
depends_on = None

_DEFAULT_TENANT_ID = "default"


def upgrade() -> None:
    op.add_column(
        "search_index_chunks",
        sa.Column(
            "tenant_id",
            sa.Text(),
            nullable=False,
            server_default=_DEFAULT_TENANT_ID,
        ),
    )
    op.execute(
        "UPDATE search_index_chunks AS chunk SET tenant_id = thing.tenant_id "
        "FROM things AS thing WHERE thing.id = chunk.thing_id"
    )
    op.create_index("ix_search_index_chunks_tenant_id", "search_index_chunks", ["tenant_id"])


def downgrade() -> None:
    scoped_rows = (
        op.get_bind()
        .execute(
            sa.text("SELECT count(*) FROM search_index_chunks WHERE tenant_id <> :default"),
            {"default": _DEFAULT_TENANT_ID},
        )
        .scalar_one()
    )
    if scoped_rows:
        raise RuntimeError(
            f"Refusing to downgrade: search_index_chunks has {scoped_rows} row(s) outside "
            f"the '{_DEFAULT_TENANT_ID}' tenant. Delete or move them first."
        )
    op.drop_index("ix_search_index_chunks_tenant_id", table_name="search_index_chunks")
    op.drop_column("search_index_chunks", "tenant_id")
