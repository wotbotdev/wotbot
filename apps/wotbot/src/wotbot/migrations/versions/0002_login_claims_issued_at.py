"""Remember how recent the login claims applied to an account are.

Older tokens then cannot bring back a role or groups a newer login removed.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_login_claims_issued_at"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("login_claims_issued_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("users", "login_claims_issued_at")
