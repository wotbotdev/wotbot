"""Ask the sign-in provider during a session whether the person may still work.

A session keeps the provider's refresh token, encrypted with a key made from
the session token, which the database does not have. Sessions that exist
already have none and last as long as before.

``users.login_confirmed_at`` is when the provider last confirmed an account.
API keys and jobs of accounts that joined by the tenant's rule depend on it.
"""

import sqlalchemy as sa
from alembic import op

revision = "0017_session_checks"
down_revision = "0016_login_groups"
branch_labels = None
depends_on = None

_SESSION_TIMES = ("checked_at", "next_check_at", "checking_until")


def upgrade() -> None:
    op.add_column("user_sessions", sa.Column("refresh_token", sa.LargeBinary(), nullable=True))
    for name in _SESSION_TIMES:
        op.add_column("user_sessions", sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "users", sa.Column("login_confirmed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.execute("UPDATE users SET login_confirmed_at = last_login_at")


def downgrade() -> None:
    op.drop_column("users", "login_confirmed_at")
    for name in reversed(_SESSION_TIMES):
        op.drop_column("user_sessions", name)
    op.drop_column("user_sessions", "refresh_token")
