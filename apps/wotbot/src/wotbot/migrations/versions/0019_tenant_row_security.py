"""Enforce the tenant boundary in Postgres with row-level security.

Creates the ``wotbot_app`` role (no login, no superuser, no BYPASSRLS) that the
runtime engine switches to on every connection, grants it ordinary data access,
and adds a policy to every tenant-scoped table that admits only rows of the
tenant in the transaction setting ``wotbot.tenant_id``, or of any tenant while
``wotbot.all_tenants`` is ``on``. Without those settings a connection sees no
tenant rows.

Migrations themselves keep running as the configured user, which owns the
tables and therefore is not subject to the (non-forced) policies.

Roles are shared by all databases of a Postgres cluster, so the downgrade only
removes this database's policies and privileges and keeps the role.
"""

from alembic import op

revision = "0019_tenant_row_security"
down_revision = "0018_thing_credential_tenant"
branch_labels = None
depends_on = None

_ROLE = "wotbot_app"
_TABLES = (
    "things",
    "thing_credentials",
    "discovery_sources",
    "discovery_source_credentials",
    "search_index_chunks",
)
_POLICY = "tenant_isolation"
_RULE = (
    "tenant_id = current_setting('wotbot.tenant_id', true) "
    "OR current_setting('wotbot.all_tenants', true) = 'on'"
)


def upgrade() -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{_ROLE}') THEN
                CREATE ROLE {_ROLE} NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB
                    NOCREATEROLE NOREPLICATION NOBYPASSRLS;
            END IF;
        END
        $$
        """
    )
    # The runtime connects as the configured user and switches with SET ROLE,
    # which needs membership. Creating the role does not confer it on
    # Postgres 16+ (only ADMIN), so grant it explicitly. When an administrator
    # created the role, this may not be allowed; their grant must then exist,
    # which the service checks at startup.
    op.execute(
        f"""
        DO $$
        BEGIN
            EXECUTE format('GRANT {_ROLE} TO %I', current_user);
        EXCEPTION WHEN insufficient_privilege THEN
            RAISE NOTICE 'Could not grant {_ROLE} to %; relying on an existing grant',
                current_user;
        END
        $$
        """
    )

    op.execute(f"GRANT USAGE ON SCHEMA public TO {_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {_ROLE}")
    op.execute(f"GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO {_ROLE}")
    # Tables and sequences that later migrations (and the LangGraph checkpointer)
    # create as the configured user.
    op.execute(
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {_ROLE}"
    )
    op.execute(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO {_ROLE}"
    )
    op.execute(f"REVOKE ALL ON alembic_version FROM {_ROLE}")

    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {_POLICY} ON {table} TO {_ROLE} USING ({_RULE}) WITH CHECK ({_RULE})"
        )


def downgrade() -> None:
    for table in _TABLES:
        op.execute(f"DROP POLICY IF EXISTS {_POLICY} ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")

    op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM {_ROLE}")
    op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM {_ROLE}")
    op.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {_ROLE}")
    op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {_ROLE}")
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {_ROLE}")
