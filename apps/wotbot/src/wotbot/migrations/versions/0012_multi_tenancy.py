"""Tenants, users and who may see what, enforced by Postgres.

* Tenants: a registry with the ``default`` tenant, and a ``tenant_id`` on every
  table with tenant data. Everything that exists stays in ``default``.
* Users with roles, their login sessions and sign-ins in progress; API keys and
  chats remember the user they belong to.
* Jobs and panels remember who made them; existing ones take the API key of
  the agent conversation they came from.
* Short-lived run tokens with which code the agent runs reaches devices.
* Things shared with people of the tenant, to view or to use. Existing Things
  are shared with their whole tenant to view, so nobody loses sight of them.
* ``things:operate`` for keys that may change Things, which could act before.
* Row-level security: the ``wotbot_app`` role (no login, no superuser, no
  BYPASSRLS), which the runtime engine switches to on every connection, gets
  ordinary data access. On each tenant table a policy admits only rows of the
  tenant in ``wotbot.tenant_id``, or of any tenant while ``wotbot.all_tenants``
  is ``on``; without those settings a connection sees no tenant rows. On top,
  restrictive policies admit only the Things the caller may see (see
  ``wotbot.catalog.sharing``) and let only Thing managers write Things, shares
  and credentials, or see credentials.

Migrations keep running as the configured user, which owns the tables and is
therefore not subject to the (non-forced) policies. Roles are shared by all
databases of a Postgres cluster, so the downgrade removes this database's
policies and privileges and keeps the role.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0012_multi_tenancy"
down_revision = "0011_panel_narrow_screenshot"
branch_labels = None
depends_on = None

_DEFAULT = "default"
_ROLE = "wotbot_app"

# Tables that get a tenant_id here; users and thing_shares are created with one.
_TENANT_COLUMNS = (
    "things",
    "discovery_sources",
    "discovery_source_credentials",
    "search_index_chunks",
    "thing_credentials",
    "jobs",
    "job_runs",
    "job_run_events",
    "virtual_record_things",
    "virtual_records",
    "panels",
    "panel_versions",
    "panel_data",
    "panel_validation_reports",
    "virtual_things",
    "virtual_thing_bindings",
)
# Tables under the tenant policy (``wotbot.tenants.rls.TENANT_TABLES``).
_TENANT_TABLES = (*_TENANT_COLUMNS, "users", "thing_shares")

_TENANT_RULE = (
    "tenant_id = current_setting('wotbot.tenant_id', true) "
    "OR current_setting('wotbot.all_tenants', true) = 'on'"
)
# Every Thing: for Thing managers, and across all tenants (platform services).
_ALL = (
    "(current_setting('wotbot.thing_access', true) = 'all' "
    "OR current_setting('wotbot.all_tenants', true) = 'on')"
)
_FOR_CALLER = "user_id IS NULL OR user_id = current_setting('wotbot.user_id', true)"
_SHARED = (
    f"{_ALL} OR EXISTS (SELECT 1 FROM thing_shares AS share "
    "WHERE share.thing_id = things.id AND (share.user_id IS NULL "
    "OR share.user_id = current_setting('wotbot.user_id', true)))"
)
_THING_VISIBLE = (
    f"{_ALL} OR EXISTS (SELECT 1 FROM things WHERE things.id = search_index_chunks.thing_id)"
)
# (table, policy, command, USING, WITH CHECK)
_SHARING_POLICIES = (
    # See shared Things; only managers add or change them...
    ("things", "thing_sharing", "ALL", _SHARED, _ALL),
    # ... or delete them.
    ("things", "thing_sharing_delete", "DELETE", _ALL, None),
    # People see the shares that concern them; only managers change shares.
    ("thing_shares", "thing_sharing", "ALL", f"{_ALL} OR {_FOR_CALLER}", _ALL),
    ("thing_shares", "thing_sharing_delete", "DELETE", _ALL, None),
    # Search finds only Things the caller sees.
    ("search_index_chunks", "thing_sharing", "SELECT", _THING_VISIBLE, None),
    # Using a Thing applies its credentials without showing them to anyone
    # but managers (and the WoT runtime, which reads across tenants).
    ("thing_credentials", "thing_sharing", "ALL", _ALL, _ALL),
)


def _timestamp(name: str) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


def upgrade() -> None:
    _create_tenants()
    _create_users()
    _add_owners()
    op.create_table(
        "run_tokens",
        sa.Column("token_hash", sa.Text(), primary_key=True),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("scopes", postgresql.JSONB(), nullable=False),
        sa.Column("user_id", sa.Text()),
        sa.Column("api_key_id", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    _create_thing_shares()
    op.execute(
        """
        UPDATE api_keys SET scopes = scopes || '["things:operate"]'::jsonb
        WHERE scopes @> '["things:write"]'::jsonb
          AND NOT scopes @> '["things:operate"]'::jsonb
        """
    )
    _enable_row_security()


def _create_tenants() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=sa.text("''")),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.Column("prompt_extra", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("branding", postgresql.JSONB(), nullable=False, server_default="{}"),
    )
    op.execute(
        sa.text("INSERT INTO tenants (id, title) VALUES (:id, 'Default')").bindparams(id=_DEFAULT)
    )
    for table in _TENANT_COLUMNS:
        op.add_column(
            table, sa.Column("tenant_id", sa.Text(), nullable=False, server_default=_DEFAULT)
        )
        op.create_index(f"ix_{table}_tenant_id", table, ["tenant_id"])
    op.drop_constraint("uq_discovery_source_identity", "discovery_sources", type_="unique")
    op.create_unique_constraint(
        "uq_discovery_source_identity",
        "discovery_sources",
        ["tenant_id", "provider", "external_id"],
    )
    op.add_column(
        "api_keys", sa.Column("tenant_id", sa.Text(), nullable=False, server_default=_DEFAULT)
    )
    op.create_index("ix_api_keys_tenant_id", "api_keys", ["tenant_id"])
    op.create_foreign_key(
        "fk_api_keys_tenant_id", "api_keys", "tenants", ["tenant_id"], ["id"], ondelete="RESTRICT"
    )
    op.add_column(
        "threads", sa.Column("tenant_id", sa.String(), nullable=False, server_default=_DEFAULT)
    )
    op.create_index("ix_threads_tenant_id", "threads", ["tenant_id"])


def _create_users() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Text(),
            sa.ForeignKey("tenants.id", ondelete="RESTRICT", name="fk_users_tenant_id"),
            nullable=False,
        ),
        sa.Column("email", sa.Text(), nullable=False, unique=True),
        sa.Column("display_name", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("oidc_issuer", sa.Text()),
        sa.Column("oidc_subject", sa.Text()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.Column("last_login_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("role IN ('member', 'admin', 'platform_admin')", name="ck_users_role"),
        sa.UniqueConstraint("oidc_issuer", "oidc_subject", name="uq_users_oidc_identity"),
        # Target of the composite foreign key of thing_shares.
        sa.UniqueConstraint("tenant_id", "id", name="uq_users_tenant_id_id"),
    )
    op.create_index("ix_users_tenant_id", "users", ["tenant_id"])
    op.create_table(
        "user_sessions",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("token_hash", sa.Text(), nullable=False, unique=True),
        sa.Column(
            "user_id",
            sa.Text(),
            sa.ForeignKey("users.id", ondelete="CASCADE", name="fk_user_sessions_user_id"),
            nullable=False,
        ),
        _timestamp("created_at"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])
    op.create_table(
        "login_attempts",
        sa.Column("state_hash", sa.Text(), primary_key=True),
        sa.Column("nonce", sa.Text(), nullable=False),
        sa.Column("code_verifier", sa.Text(), nullable=False),
        sa.Column("return_to", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )


def _add_owners() -> None:
    op.add_column("api_keys", sa.Column("owner_user_id", sa.Text()))
    op.create_index("ix_api_keys_owner_user_id", "api_keys", ["owner_user_id"])
    op.create_foreign_key(
        "fk_api_keys_owner_user_id",
        "api_keys",
        "users",
        ["owner_user_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.add_column("threads", sa.Column("owner_user_id", sa.String()))
    op.create_index("ix_threads_owner_user_id", "threads", ["owner_user_id"])
    op.create_foreign_key(
        "fk_threads_owner_user_id",
        "threads",
        "users",
        ["owner_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    # Plain IDs: a job or panel stays for admins when its owner is gone.
    for table, index in (("jobs", "idx_jobs_owner_user"), ("panels", "idx_panels_owner_user")):
        op.add_column(table, sa.Column("owner_user_id", sa.Text()))
        op.add_column(table, sa.Column("owner_api_key_id", sa.Text()))
        op.create_index(index, table, ["owner_user_id"])
    # No users exist yet, so only agent API conversations have an owner.
    op.execute(
        "UPDATE jobs AS job SET owner_api_key_id = thread.owner_api_key_id "
        "FROM threads AS thread WHERE thread.id = job.created_from_thread_id"
    )
    op.execute(
        "UPDATE panels AS panel SET owner_api_key_id = thread.owner_api_key_id "
        "FROM threads AS thread WHERE thread.id = panel.source_thread_id"
    )


def _create_thing_shares() -> None:
    op.create_unique_constraint("uq_things_tenant_id_id", "things", ["tenant_id", "id"])
    op.create_table(
        "thing_shares",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.Text(), nullable=False, server_default=_DEFAULT),
        sa.Column("thing_id", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Text()),
        sa.Column("level", sa.Text(), nullable=False),
        sa.Column("created_by", sa.Text()),
        _timestamp("created_at"),
        sa.CheckConstraint("level IN ('view', 'use')", name="ck_thing_shares_level"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "thing_id"],
            ["things.tenant_id", "things.id"],
            ondelete="CASCADE",
            name="fk_thing_shares_thing",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_thing_shares_user",
        ),
    )
    op.create_index("ix_thing_shares_tenant_id", "thing_shares", ["tenant_id"])
    op.create_index(
        "uq_thing_shares_grantee",
        "thing_shares",
        ["thing_id", "user_id"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    op.execute(
        "INSERT INTO thing_shares (tenant_id, thing_id, user_id, level) "
        "SELECT tenant_id, id, NULL, 'view' FROM things"
    )


def _enable_row_security() -> None:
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
    for table in _TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} TO {_ROLE} "
            f"USING ({_TENANT_RULE}) WITH CHECK ({_TENANT_RULE})"
        )
    for table, name, command, using, check in _SHARING_POLICIES:
        statement = (
            f"CREATE POLICY {name} ON {table} AS RESTRICTIVE FOR {command} TO {_ROLE} "
            f"USING ({using})"
        )
        if check is not None:
            statement += f" WITH CHECK ({check})"
        op.execute(statement)


def downgrade() -> None:
    connection = op.get_bind()
    others = connection.execute(
        sa.text("SELECT count(*) FROM tenants WHERE id <> :default"), {"default": _DEFAULT}
    ).scalar_one()
    if others:
        raise RuntimeError(
            f"Refusing to downgrade: {others} tenant(s) besides '{_DEFAULT}' exist. "
            "Delete them first."
        )
    for table in (*_TENANT_COLUMNS, "api_keys", "threads"):
        scoped_rows = connection.execute(
            sa.text(f"SELECT count(*) FROM {table} WHERE tenant_id <> :default"),
            {"default": _DEFAULT},
        ).scalar_one()
        if scoped_rows:
            raise RuntimeError(
                f"Refusing to downgrade: {table} has {scoped_rows} row(s) outside the "
                f"'{_DEFAULT}' tenant. Delete or move them first."
            )

    for table, name, *_ in _SHARING_POLICIES:
        op.execute(f"DROP POLICY IF EXISTS {name} ON {table}")
    for table in _TENANT_TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM {_ROLE}")
    op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM {_ROLE}")
    op.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {_ROLE}")
    op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {_ROLE}")
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {_ROLE}")

    op.execute("UPDATE api_keys SET scopes = scopes - 'things:operate'")
    op.drop_table("thing_shares")
    op.drop_constraint("uq_things_tenant_id_id", "things", type_="unique")
    op.drop_table("run_tokens")
    for table, index in (("panels", "idx_panels_owner_user"), ("jobs", "idx_jobs_owner_user")):
        op.drop_index(index, table_name=table)
        op.drop_column(table, "owner_api_key_id")
        op.drop_column(table, "owner_user_id")
    op.drop_constraint("fk_threads_owner_user_id", "threads", type_="foreignkey")
    op.drop_index("ix_threads_owner_user_id", table_name="threads")
    op.drop_column("threads", "owner_user_id")
    op.drop_constraint("fk_api_keys_owner_user_id", "api_keys", type_="foreignkey")
    op.drop_index("ix_api_keys_owner_user_id", table_name="api_keys")
    op.drop_column("api_keys", "owner_user_id")
    op.drop_table("login_attempts")
    op.drop_index("ix_user_sessions_user_id", table_name="user_sessions")
    op.drop_table("user_sessions")
    op.drop_index("ix_users_tenant_id", table_name="users")
    op.drop_table("users")

    op.drop_index("ix_threads_tenant_id", table_name="threads")
    op.drop_column("threads", "tenant_id")
    op.drop_constraint("fk_api_keys_tenant_id", "api_keys", type_="foreignkey")
    op.drop_index("ix_api_keys_tenant_id", table_name="api_keys")
    op.drop_column("api_keys", "tenant_id")
    op.drop_constraint("uq_discovery_source_identity", "discovery_sources", type_="unique")
    op.create_unique_constraint(
        "uq_discovery_source_identity", "discovery_sources", ["provider", "external_id"]
    )
    for table in reversed(_TENANT_COLUMNS):
        op.drop_index(f"ix_{table}_tenant_id", table_name=table)
        op.drop_column(table, "tenant_id")
    op.drop_table("tenants")
