"""Let keys that could operate devices keep doing so.

Writing properties and invoking actions needed ``things:write`` until
``things:operate`` became its own right. Keys with ``things:write`` get it, so
they work as before; keys that could only read Things still cannot operate them.
"""

from alembic import op

revision = "0027_things_operate"
down_revision = "0026_thing_shares"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE api_keys SET scopes = scopes || '["things:operate"]'::jsonb
        WHERE scopes @> '["things:write"]'::jsonb
          AND NOT scopes @> '["things:operate"]'::jsonb
        """
    )


def downgrade() -> None:
    op.execute("UPDATE api_keys SET scopes = scopes - 'things:operate'")
