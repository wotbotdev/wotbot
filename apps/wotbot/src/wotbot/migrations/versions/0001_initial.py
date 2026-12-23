"""The WoTBot 0.4.0 schema.

0.4.0 starts from a new database: it does not upgrade one created by 0.3 or
earlier (``core.database`` refuses those). The schema itself is in
``0001_initial.sql``. This migration adds what depends on the installation:

* Row-level security: a role of this database (``wotbot_app_<database>``, no
  login, no superuser, no BYPASSRLS), which the runtime engine switches to on
  every connection, gets ordinary data access. On each tenant table a policy
  admits only rows of the tenant in ``wotbot.tenant_id``, or of any tenant while
  ``wotbot.all_tenants`` is ``on``; without those settings a connection sees no
  tenant rows. On top, restrictive policies admit only the Things the caller may
  see (see ``wotbot.catalog.sharing``) and let only Thing managers write Things,
  shares and credentials, or see credentials.
* The size of search embeddings, ``SEARCH_VECTOR_DIMENSIONS``.
* The ``default`` tenant, which signs in with the deployment-wide provider when
  ``OIDC_ISSUER`` and ``OIDC_CLIENT_ID`` are set.

Migrations run as the configured user, which owns the tables and is therefore
not subject to the (non-forced) policies. Roles are shared by all databases of a
Postgres server. One role for every installation would let the database user of
one read and change the data of another, so each database has its own. An
administrator may have created it beforehand.
"""

import hashlib
import re
from pathlib import Path

import sqlalchemy as sa
from alembic import op

from wotbot.core.config import get_settings
from wotbot.core.database import sqlalchemy_url

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

_DEFAULT = "default"
_ROLE_PLACEHOLDER = "__APP_ROLE__"
_DIMENSIONS_PLACEHOLDER = "__VECTOR_DIMENSIONS__"


def _app_role() -> str:
    """The row-level security role of this database (see docs/administration/tenants.md)."""
    if op.get_context().as_sql:
        database = sa.make_url(sqlalchemy_url(get_settings().registry_database_url)).database or ""
    else:
        database = op.get_bind().scalar(sa.text("SELECT current_database()"))
    # Names longer than 63 bytes are cut off, and others would need escaping.
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,52}", database):
        database = hashlib.sha256(database.encode()).hexdigest()[:32]
    return f"wotbot_app_{database}"


def _create_role(role: str) -> None:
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


def upgrade() -> None:
    settings = get_settings()
    role = _app_role()
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    _create_role(role)
    schema = Path(__file__).with_suffix(".sql").read_text()
    schema = schema.replace(_ROLE_PLACEHOLDER, f'"{role}"')
    # Embeddings keep the size they were created with (see SEARCH_VECTOR_DIMENSIONS).
    schema = schema.replace(_DIMENSIONS_PLACEHOLDER, str(int(settings.search_vector_dimensions)))
    if op.get_context().as_sql:
        op.execute(schema)
    else:
        # As one script: function bodies contain semicolons and no parameters apply.
        op.get_bind().exec_driver_sql(schema)
    provider = "legacy" if settings.oidc_issuer and settings.oidc_client_id else None
    op.execute(
        sa.text(
            "INSERT INTO tenants (id, title, oidc_provider) VALUES (:id, 'Default', :provider)"
        ).bindparams(id=_DEFAULT, provider=provider)
    )


def downgrade() -> None:
    raise NotImplementedError("0001_initial is the first schema; drop the database instead.")
