"""Scope jobs, panels and virtual Things to tenants, under row-level security.

Every table gets a tenant_id, taken from its parent where it has one: job runs,
events and record Things from their job, records from their record Thing,
panel versions from their panel, bindings from their virtual Thing. Jobs,
panels and validation reports take the tenant of the chat they came from,
virtual Things that of their registered Thing (or chat). Anything without
such a link, including panel data, stays in the default tenant.
"""

import sqlalchemy as sa
from alembic import op

revision = "0023_tenant_jobs_panels"
down_revision = "0022_thread_owner"
branch_labels = None
depends_on = None

_DEFAULT_TENANT_ID = "default"
_ROLE = "wotbot_app"
_RULE = (
    "tenant_id = current_setting('wotbot.tenant_id', true) "
    "OR current_setting('wotbot.all_tenants', true) = 'on'"
)

# In dependency order: each table's backfill reads tables earlier in the list.
_BACKFILL: tuple[tuple[str, str | None], ...] = (
    (
        "jobs",
        "UPDATE jobs AS job SET tenant_id = thread.tenant_id FROM threads AS thread "
        "WHERE thread.id = job.created_from_thread_id",
    ),
    (
        "job_runs",
        "UPDATE job_runs AS run SET tenant_id = job.tenant_id FROM jobs AS job "
        "WHERE job.id = run.job_id",
    ),
    (
        "job_run_events",
        "UPDATE job_run_events AS event SET tenant_id = job.tenant_id FROM jobs AS job "
        "WHERE job.id = event.job_id",
    ),
    (
        "virtual_record_things",
        "UPDATE virtual_record_things AS thing SET tenant_id = job.tenant_id FROM jobs AS job "
        "WHERE job.id = thing.source_job_id",
    ),
    (
        "virtual_records",
        "UPDATE virtual_records AS record SET tenant_id = thing.tenant_id "
        "FROM virtual_record_things AS thing WHERE thing.id = record.thing_id",
    ),
    (
        "panels",
        "UPDATE panels AS panel SET tenant_id = thread.tenant_id FROM threads AS thread "
        "WHERE thread.id = panel.source_thread_id",
    ),
    (
        "panel_versions",
        "UPDATE panel_versions AS version SET tenant_id = panel.tenant_id FROM panels AS panel "
        "WHERE panel.id = version.panel_id",
    ),
    ("panel_data", None),
    (
        "panel_validation_reports",
        "UPDATE panel_validation_reports AS report SET tenant_id = thread.tenant_id "
        "FROM threads AS thread WHERE thread.id = report.thread_id",
    ),
    (
        "virtual_things",
        "UPDATE virtual_things AS virtual SET tenant_id = COALESCE("
        "(SELECT thing.tenant_id FROM things AS thing WHERE thing.id = virtual.id), "
        "(SELECT thread.tenant_id FROM threads AS thread WHERE thread.id = virtual.owner_thread_id), "
        f"'{_DEFAULT_TENANT_ID}')",
    ),
    (
        "virtual_thing_bindings",
        "UPDATE virtual_thing_bindings AS binding SET tenant_id = virtual.tenant_id "
        "FROM virtual_things AS virtual WHERE virtual.id = binding.thing_id",
    ),
)
TABLES = tuple(table for table, _ in _BACKFILL)


def upgrade() -> None:
    for table, backfill in _BACKFILL:
        op.add_column(
            table,
            sa.Column("tenant_id", sa.Text(), nullable=False, server_default=_DEFAULT_TENANT_ID),
        )
        if backfill:
            op.execute(backfill)
        op.create_index(f"ix_{table}_tenant_id", table, ["tenant_id"])
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} TO {_ROLE} "
            f"USING ({_RULE}) WITH CHECK ({_RULE})"
        )


def downgrade() -> None:
    connection = op.get_bind()
    for table in TABLES:
        scoped_rows = connection.execute(
            sa.text(f"SELECT count(*) FROM {table} WHERE tenant_id <> :default"),
            {"default": _DEFAULT_TENANT_ID},
        ).scalar_one()
        if scoped_rows:
            raise RuntimeError(
                f"Refusing to downgrade: {table} has {scoped_rows} row(s) outside the "
                f"'{_DEFAULT_TENANT_ID}' tenant. Delete or move them first."
            )
    for table in reversed(TABLES):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
        op.drop_index(f"ix_{table}_tenant_id", table_name=table)
        op.drop_column(table, "tenant_id")
