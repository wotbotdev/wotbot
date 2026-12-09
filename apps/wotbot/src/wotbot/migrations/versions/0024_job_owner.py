"""Remember who created a job: it is private to them and acts with their rights.

Existing jobs take the owner of the chat or agent API conversation they were
created from. The rest (created without sign-in) stay without an owner: they
run for the operator, and only people with jobs:manage see them.
"""

import sqlalchemy as sa
from alembic import op

revision = "0024_job_owner"
down_revision = "0023_tenant_jobs_panels"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("owner_user_id", sa.Text()))
    op.add_column("jobs", sa.Column("owner_api_key_id", sa.Text()))
    op.create_index("idx_jobs_owner_user", "jobs", ["owner_user_id"])
    op.execute(
        "UPDATE jobs AS job "
        "SET owner_user_id = thread.owner_user_id, owner_api_key_id = thread.owner_api_key_id "
        "FROM threads AS thread WHERE thread.id = job.created_from_thread_id"
    )


def downgrade() -> None:
    op.drop_index("idx_jobs_owner_user", table_name="jobs")
    op.drop_column("jobs", "owner_api_key_id")
    op.drop_column("jobs", "owner_user_id")
