"""Tenants, users and who may see what, enforced by Postgres.

* Tenants: a registry with the ``default`` tenant, and a ``tenant_id`` on every
  table with tenant data. Existing workspace data goes to the default tenant.
* Platform accounts and keys have no tenant. Audit entries are append-only.
* Tenants select their own sign-in provider, features and inference profile.
* Users with roles, their login sessions and sign-ins in progress; API keys and
  chats remember the user they belong to.
* Jobs and panels remember who made them; existing ones take the API key of
  the agent conversation they came from, or of the job that made them. A job
  whose conversation is gone waits for an administrator to take it over.
* Short-lived run tokens with which code the agent runs reaches devices.
* Things shared with people of the tenant, to view or to use. Existing Things
  are shared with their whole tenant to view, so nobody loses sight of them.
* ``things:operate`` for keys that may change Things, which could act before.
* Row-level security: a role of this database (``wotbot_app_<database>``, no
  login, no superuser, no BYPASSRLS), which the runtime engine switches to on
  every connection, gets ordinary data access. On each tenant table a policy
  admits only rows of the tenant in ``wotbot.tenant_id``, or of any tenant while
  ``wotbot.all_tenants`` is ``on``; without those settings a connection sees no
  tenant rows. On top, restrictive policies admit only the Things the caller may
  see (see ``wotbot.catalog.sharing``) and let only Thing managers write Things,
  shares and credentials, or see credentials.
* Search compares with everything the caller may see, so its vector index goes.

Migrations keep running as the configured user, which owns the tables and is
therefore not subject to the (non-forced) policies. Roles are shared by all
databases of a Postgres server. One role for every installation would let the
database user of one read and change the data of another, so each database has
its own. An administrator may have created it, so the downgrade removes its
policies and privileges and keeps the role.
"""

import hashlib
import re

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from wotbot.core.config import get_settings
from wotbot.core.database import sqlalchemy_url

revision = "0012_multi_tenancy"
down_revision = "0011_panel_narrow_screenshot"
branch_labels = None
depends_on = None

_DEFAULT = "default"

# Existing workspace tables that acquire a tenant_id with the default tenant.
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
# Restrict deletion until all dependent rows have been removed.
_TENANT_REFERENCES = (
    *_TENANT_COLUMNS,
    "threads",
    "api_keys",
    "users",
    "run_tokens",
    "thing_shares",
)

# Tables under the tenant policy (``wotbot.tenants.rls.TENANT_TABLES``).
_TENANT_TABLES = (*_TENANT_COLUMNS, "users", "thing_shares")

# What the runtime role may use. Later migrations must grant it their new tables.
# The LangGraph checkpoint tables are left out: only the checkpointer reads them.
_APP_TABLES = (
    *_TENANT_TABLES,
    "tenants",
    "user_sessions",
    "login_attempts",
    "run_tokens",
    "api_keys",
    "threads",
    "thing_event_outbox",
    "a2a_tasks",
    "a2a_messages",
    "a2a_artifacts",
    "agent_subscriptions",
)

# Who made each existing job and panel. No users exist yet, so only API keys own
# anything. Agent conversations belong to a key but are deleted after their
# retention period. ``lost`` marks jobs whose conversation is gone, which may
# have been a key's. Jobs made without a conversation say ``manual:<id>``, and a
# job made by another job's run belongs to whoever owns that one. The artifact
# list of the agent API outlives conversations and still names a panel's key.
ORIGINS = """
    WITH RECURSIVE job_origin AS (
        SELECT job.id, job.job_thread_id, thread.owner_api_key_id AS owner,
            thread.id IS NULL AND job.created_from_thread_id <> 'manual:' || job.id AS lost
        FROM jobs AS job
        LEFT JOIN threads AS thread ON thread.id = job.created_from_thread_id
        WHERE NOT EXISTS (
            SELECT 1 FROM jobs AS parent WHERE parent.job_thread_id = job.created_from_thread_id
        )
        UNION ALL
        SELECT job.id, job.job_thread_id, parent.owner, parent.lost
        FROM jobs AS job JOIN job_origin AS parent
            ON parent.job_thread_id = job.created_from_thread_id
    ), panel_origin AS (
        SELECT panel.id, CASE
            WHEN job.id IS NOT NULL THEN job.owner
            WHEN thread.id IS NOT NULL THEN thread.owner_api_key_id
            ELSE (
                SELECT artifact.owner FROM panel_versions AS version
                JOIN a2a_artifacts AS artifact ON artifact.panel_version_id = version.id
                WHERE version.panel_id = panel.id AND version.version = 1
                ORDER BY artifact.created_at LIMIT 1
            ) END AS owner
        FROM panels AS panel
        LEFT JOIN threads AS thread ON thread.id = panel.source_thread_id
        LEFT JOIN job_origin AS job ON job.job_thread_id = panel.source_thread_id
    )
"""

_VECTOR_INDEX = "idx_search_index_chunks_embedding_hnsw"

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


def _app_role() -> str:
    """The row-level security role of this database (see the README)."""
    if op.get_context().as_sql:
        database = sa.make_url(sqlalchemy_url(get_settings().DATABASE_URL)).database or ""
    else:
        database = op.get_bind().scalar(sa.text("SELECT current_database()"))
    # Names longer than 63 bytes are cut off, and others would need escaping.
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,52}", database):
        database = hashlib.sha256(database.encode()).hexdigest()[:32]
    return f"wotbot_app_{database}"


def upgrade() -> None:
    _create_tenants()
    _create_users()
    _migrate_keys()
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
    for table in _TENANT_REFERENCES:
        op.create_foreign_key(
            f"fk_{table}_tenant_id", table, "tenants", ["tenant_id"], ["id"], ondelete="RESTRICT"
        )
    _create_platform_audit()
    op.drop_index(_VECTOR_INDEX, table_name="search_index_chunks", if_exists=True)
    _enable_row_security(_app_role())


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
        sa.Column("status", sa.Text(), nullable=False, server_default="active"),
        sa.Column("features", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("inference_profile", sa.Text()),
        sa.Column("embedding_signature", sa.Text()),
        sa.Column("index_status", sa.Text(), nullable=False, server_default="ready"),
        sa.Column("reconcile_id", sa.Text()),
        sa.Column("oidc_provider", sa.Text()),
        sa.CheckConstraint(
            "status IN ('active', 'suspended') AND (id <> 'default' OR status = 'active')",
            name="ck_tenant_status",
        ),
    )
    settings = get_settings()
    provider = "legacy" if settings.oidc_issuer and settings.oidc_client_id else None
    op.execute(
        sa.text(
            "INSERT INTO tenants (id, title, oidc_provider) VALUES (:id, 'Default', :provider)"
        ).bindparams(id=_DEFAULT, provider=provider)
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
        "threads", sa.Column("tenant_id", sa.String(), nullable=False, server_default=_DEFAULT)
    )
    op.create_index("ix_threads_tenant_id", "threads", ["tenant_id"])


def _create_users() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("tenant_id", sa.Text()),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("oidc_issuer", sa.Text()),
        sa.Column("oidc_subject", sa.Text()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.Column("last_login_at", sa.DateTime(timezone=True)),
        sa.Column("oidc_provider", sa.Text()),
        sa.CheckConstraint("role IN ('member', 'admin', 'platform_admin')", name="ck_users_role"),
        sa.CheckConstraint(
            "(role='platform_admin') = (tenant_id IS NULL)", name="ck_users_membership"
        ),
        sa.UniqueConstraint("tenant_id", "email", name="uq_users_tenant_email"),
        sa.UniqueConstraint(
            "tenant_id", "oidc_issuer", "oidc_subject", name="uq_users_tenant_identity"
        ),
        # Target of the composite foreign key of thing_shares.
        sa.UniqueConstraint("tenant_id", "id", name="uq_users_tenant_id_id"),
    )
    # NULL tenant IDs do not collide in the tenant constraints.
    for suffix, columns in (("email", ["email"]), ("identity", ["oidc_issuer", "oidc_subject"])):
        op.create_index(
            "uq_users_platform_" + suffix,
            "users",
            columns,
            unique=True,
            postgresql_where=sa.text("tenant_id IS NULL"),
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
        sa.Column("tenant_id", sa.Text()),
        sa.Column("provider_id", sa.Text(), nullable=False),
        sa.Column("provider_version", sa.Text(), nullable=False),
        sa.Column("ui_origin", sa.Text(), nullable=False),
    )
    op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])
    op.create_table(
        "login_attempts",
        sa.Column("state_hash", sa.Text(), primary_key=True),
        sa.Column("nonce", sa.Text(), nullable=False),
        sa.Column("code_verifier", sa.Text(), nullable=False),
        sa.Column("return_to", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tenant_id", sa.Text()),
        sa.Column("provider_id", sa.Text(), nullable=False),
        sa.Column("provider_version", sa.Text(), nullable=False),
        sa.Column("ui_origin", sa.Text(), nullable=False),
        sa.Column("probe", sa.Boolean(), nullable=False),
    )


def _migrate_keys() -> None:
    op.add_column("api_keys", sa.Column("tenant_id", sa.Text()))
    # The release bootstrap key has ordinary workspace scopes. Its name
    # and user ID can also belong to integration keys, so match the token.
    token = get_settings().INIT_ADMIN_TOKEN
    bootstrap_hash = hashlib.sha256(token.encode()).hexdigest() if token else None
    op.execute(
        sa.text("""UPDATE api_keys SET tenant_id = :tenant
            WHERE key_hash IS DISTINCT FROM :bootstrap_hash
            AND NOT scopes @> '["platform:manage"]'::jsonb""").bindparams(
            tenant=_DEFAULT, bootstrap_hash=bootstrap_hash
        )
    )
    op.execute("""UPDATE api_keys SET scopes = '["platform:manage"]'::jsonb
        WHERE tenant_id IS NULL""")
    op.execute("""UPDATE api_keys SET scopes = scopes || '["things:operate"]'::jsonb
        WHERE scopes @> '["things:write"]'::jsonb
        AND NOT scopes @> '["things:operate"]'::jsonb""")
    op.create_index("ix_api_keys_tenant_id", "api_keys", ["tenant_id"])
    op.create_check_constraint(
        "ck_api_keys_context",
        "api_keys",
        """(tenant_id IS NULL AND scopes='["platform:manage"]'::jsonb)
        OR (tenant_id IS NOT NULL AND NOT (scopes @> '["platform:manage"]'::jsonb))""",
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
    op.add_column(
        "jobs", sa.Column("queue_revision", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column(
        "jobs",
        sa.Column("requires_reassignment", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_check_constraint(
        "ck_jobs_reassignment", "jobs", "NOT requires_reassignment OR NOT enabled"
    )
    for table, origin in (("jobs", "job_origin"), ("panels", "panel_origin")):
        op.execute(
            f"{ORIGINS} UPDATE {table} AS item SET owner_api_key_id = origin.owner "
            f"FROM {origin} AS origin WHERE origin.id = item.id"
        )
    pause = """enabled = false, requires_reassignment = true,
        queue_revision = queue_revision + 1, next_run_at = NULL"""
    op.execute(f"""UPDATE jobs SET {pause},
        last_error = 'Owner lost tenant access. Reassign before enabling.'
        WHERE owner_api_key_id IN (SELECT id FROM api_keys WHERE tenant_id IS NULL)""")
    # Without an owner a job runs with administrator rights. Let an
    # administrator decide that, since the job may have been an agent key's.
    op.execute(f"""{ORIGINS} UPDATE jobs AS item SET {pause},
        last_error = 'The conversation that created this job no longer exists, so its '
            'owner is unknown. Reassign before enabling.'
        FROM job_origin AS origin WHERE origin.id = item.id AND origin.lost""")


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


def _create_platform_audit() -> None:
    op.create_table(
        "platform_audit",
        sa.Column("id", sa.Text(), primary_key=True),
        _timestamp("created_at"),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Text()),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("resource_id", sa.Text()),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Text(), nullable=False),
    )
    op.create_index("ix_platform_audit_created_at", "platform_audit", ["created_at"])


def _enable_row_security(role: str) -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{role}') THEN
                CREATE ROLE "{role}" NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB
                    NOCREATEROLE NOREPLICATION NOBYPASSRLS;
            END IF;
        EXCEPTION WHEN insufficient_privilege THEN
            RAISE insufficient_privilege USING MESSAGE = format(
                'Cannot create the role "{role}". Have an administrator run: '
                'CREATE ROLE "{role}" NOLOGIN; GRANT "{role}" TO %I;', current_user);
        END
        $$
        """
    )
    # The runtime connects as the configured user and switches to the role,
    # which needs membership. Creating the role does not confer it on
    # Postgres 16+ (only ADMIN), so grant it explicitly. When an administrator
    # created the role, this may not be allowed; their grant must then exist,
    # which the service checks at startup.
    op.execute(
        f"""
        DO $$
        BEGIN
            EXECUTE format('GRANT "{role}" TO %I', current_user);
        EXCEPTION WHEN insufficient_privilege THEN
            RAISE NOTICE 'Could not grant "{role}" to %; relying on an existing grant',
                current_user;
        END
        $$
        """
    )
    # Only WoTBot's own tables: the schema may hold those of other applications.
    # Identity columns need no privileges on their sequences.
    op.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON {", ".join(_APP_TABLES)} TO "{role}"')
    op.execute(f'GRANT SELECT, INSERT ON platform_audit TO "{role}"')
    for table in _TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f'CREATE POLICY tenant_isolation ON {table} TO "{role}" '
            f"USING ({_TENANT_RULE}) WITH CHECK ({_TENANT_RULE})"
        )
    for table, name, command, using, check in _SHARING_POLICIES:
        statement = (
            f'CREATE POLICY {name} ON {table} AS RESTRICTIVE FOR {command} TO "{role}" '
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

    if connection.scalar(sa.text("SELECT EXISTS(SELECT FROM platform_audit)")):
        raise RuntimeError("Export and clear platform audit history before downgrade")
    if connection.scalar(sa.text("SELECT EXISTS(SELECT FROM users)")):
        raise RuntimeError("Refusing to discard user accounts and key ownership on downgrade")

    for table, name, *_ in _SHARING_POLICIES:
        op.execute(f"DROP POLICY IF EXISTS {name} ON {table}")
    for table in _TENANT_TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    role = _app_role()
    op.execute(f'REVOKE ALL ON {", ".join(_APP_TABLES)}, platform_audit FROM "{role}"')
    op.execute(f'REVOKE USAGE ON SCHEMA public FROM "{role}"')
    # As in 0001. pgvector cannot index more than 2000 dimensions this way.
    op.execute(f"""
        DO $$
        BEGIN
            IF (SELECT atttypmod FROM pg_attribute WHERE attname = 'embedding'
                AND attrelid = 'search_index_chunks'::regclass) <= 2000 THEN
                CREATE INDEX {_VECTOR_INDEX} ON search_index_chunks
                    USING hnsw (embedding vector_cosine_ops);
            END IF;
        END
        $$
    """)

    op.execute("UPDATE api_keys SET scopes = scopes - 'things:operate'")
    op.drop_table("platform_audit")
    op.drop_constraint("ck_api_keys_context", "api_keys", type_="check")
    op.drop_constraint("ck_jobs_reassignment", "jobs", type_="check")
    op.drop_column("jobs", "requires_reassignment")
    op.drop_column("jobs", "queue_revision")
    for table in reversed(_TENANT_REFERENCES):
        op.drop_constraint(f"fk_{table}_tenant_id", table, type_="foreignkey")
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
