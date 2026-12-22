"""Postgres itself keeps tenants apart, also for SQL the ORM filter never sees."""

from __future__ import annotations

import os
import unittest
from importlib.resources import files

import psycopg
import pytest
from alembic.config import Config
from sqlalchemy import create_engine, func, make_url, select, text
from sqlalchemy.exc import DBAPIError

from tests.tenant_helpers import reset_tenants
from wotbot.catalog.models import Thing
from wotbot.catalog.store import create_thing
from wotbot.core.config import get_settings
from wotbot.core.database import (
    get_connection_pool,
    get_session_factory,
    get_sqlalchemy_engine,
    init_db,
    sqlalchemy_url,
)
from wotbot.core.orm import Base
from wotbot.tenants import all_tenants_scope, tenant_scope
from wotbot.tenants.rls import TenantIsolationError, verify_tenant_isolation
from wotbot.tenants.store import create_tenant

pytestmark = pytest.mark.skipif(
    not os.getenv("WOTBOT_TEST_DATABASE_URL"),
    reason="WOTBOT_TEST_DATABASE_URL is required for Postgres tenant tests",
)


def _close_cached_handles() -> None:
    if get_connection_pool.cache_info().currsize:
        get_connection_pool().close()
    get_connection_pool.cache_clear()
    get_session_factory.cache_clear()
    if get_sqlalchemy_engine.cache_info().currsize:
        get_sqlalchemy_engine().dispose()
    get_sqlalchemy_engine.cache_clear()


def _baseline(start: str) -> str:
    """The statement of the baseline schema that begins with ``start``, for this database."""
    sql = (files("wotbot") / "migrations" / "versions" / "0001_initial.sql").read_text()
    (statement,) = [block for block in sql.split("\n\n") if block.startswith(start)]
    role = "wotbot_app_" + make_url(os.environ["WOTBOT_TEST_DATABASE_URL"]).database
    return statement.replace("__APP_ROLE__", f'"{role}"')


def _alembic_config() -> Config:
    return Config(str(files("wotbot") / "alembic.ini"))


def _td(thing_id: str) -> dict:
    return {
        "@context": "https://www.w3.org/2022/wot/td/v1.1",
        "id": thing_id,
        "title": thing_id.rsplit(":", 1)[-1],
        "securityDefinitions": {"nosec_sc": {"scheme": "nosec"}},
        "security": "nosec_sc",
    }


_THING_IDS = text("SELECT id FROM things ORDER BY id")


class TenantRowSecurityTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._saved_url = os.environ.get("REGISTRY_DATABASE_URL")
        os.environ["REGISTRY_DATABASE_URL"] = os.environ["WOTBOT_TEST_DATABASE_URL"]
        get_settings.cache_clear()
        _close_cached_handles()
        init_db()
        with get_connection_pool().connection() as connection:
            reset_tenants(connection)
            connection.commit()
        self.sessions = get_session_factory()
        with self.sessions() as session:
            for tenant_id in ("alpha", "beta"):
                create_tenant(session, tenant_id=tenant_id, title=tenant_id.title())
            session.commit()
        for tenant_id in ("alpha", "beta"):
            with tenant_scope(tenant_id), self.sessions() as session:
                create_thing(session, _td(f"urn:test:{tenant_id}-lamp"))
                session.commit()

    def tearDown(self) -> None:
        _close_cached_handles()
        if self._saved_url is None:
            os.environ.pop("REGISTRY_DATABASE_URL", None)
        else:
            os.environ["REGISTRY_DATABASE_URL"] = self._saved_url
        get_settings.cache_clear()

    def test_runtime_connections_act_as_the_row_security_role(self) -> None:
        with get_sqlalchemy_engine().connect() as connection:
            database = connection.scalar(text("SELECT current_database()"))
            role = connection.scalar(text("SELECT current_user"))
        self.assertEqual(role, f"wotbot_app_{database}")

    def test_the_role_may_use_the_tables_of_this_application_only(self) -> None:
        with get_connection_pool().connection() as connection:
            connection.execute("CREATE TABLE of_another_app (id int)")
            connection.commit()
        try:
            with get_sqlalchemy_engine().connect() as connection:
                tables = connection.execute(
                    text(
                        "SELECT relname, has_table_privilege(oid, 'SELECT, INSERT') AS usable "
                        "FROM pg_class WHERE relkind = 'r' "
                        "AND relnamespace = to_regnamespace('public')"
                    )
                ).all()
        finally:
            with get_connection_pool().connection() as connection:
                connection.execute("DROP TABLE of_another_app")
                connection.commit()
        # A migration that adds a table has to grant the role access to it.
        self.assertEqual({row.relname for row in tables if row.usable}, set(Base.metadata.tables))
        self.assertIn("of_another_app", {row.relname for row in tables})

    def test_raw_sql_only_sees_the_active_tenant(self) -> None:
        with tenant_scope("alpha"), self.sessions() as session:
            self.assertEqual(session.scalars(_THING_IDS).all(), ["urn:test:alpha-lamp"])
        with all_tenants_scope(), self.sessions() as session:
            self.assertEqual(
                session.scalars(_THING_IDS).all(), ["urn:test:alpha-lamp", "urn:test:beta-lamp"]
            )

    def test_rows_cannot_be_moved_into_another_tenant(self) -> None:
        with tenant_scope("alpha"), self.sessions() as session:
            with self.assertRaisesRegex(DBAPIError, "row-level security"):
                session.execute(text("UPDATE things SET tenant_id = 'beta'"))
            session.rollback()

    def test_rows_cannot_be_written_into_another_tenant(self) -> None:
        planted = text(
            "INSERT INTO thing_credentials (id, thing_id, security_name, scheme, credentials, "
            "tenant_id) VALUES ('c1', 'urn:test:beta-lamp', 'basic_sc', 'basic', '{}', 'beta')"
        )
        with tenant_scope("alpha"), self.sessions() as session:
            with self.assertRaisesRegex(DBAPIError, "row-level security"):
                session.execute(planted)
            session.rollback()

    def test_the_database_follows_scope_changes_within_one_transaction(self) -> None:
        count = select(func.count()).select_from(Thing)
        with tenant_scope("alpha"), self.sessions() as session:
            self.assertEqual(session.scalars(_THING_IDS).all(), ["urn:test:alpha-lamp"])
            with all_tenants_scope():
                self.assertEqual(session.scalar(count), 2)
                self.assertEqual(len(session.scalars(_THING_IDS).all()), 2)
            with tenant_scope("beta"):
                self.assertEqual(session.scalars(_THING_IDS).all(), ["urn:test:beta-lamp"])
            self.assertEqual(session.scalars(_THING_IDS).all(), ["urn:test:alpha-lamp"])

    def test_connections_without_tenant_settings_see_no_tenant_rows(self) -> None:
        # Core connections do not go through the session hooks: they fail closed.
        with get_sqlalchemy_engine().connect() as connection:
            self.assertEqual(connection.scalar(text("SELECT count(*) FROM things")), 0)

    def test_startup_check_refuses_a_role_that_bypasses_row_security(self) -> None:
        privileged = create_engine(sqlalchemy_url(os.environ["WOTBOT_TEST_DATABASE_URL"]))
        try:
            with self.assertRaisesRegex(TenantIsolationError, "bypasses row-level security"):
                verify_tenant_isolation(privileged)
        finally:
            privileged.dispose()

    def test_startup_refuses_owner_bypass_even_with_row_security_enabled(self) -> None:
        from unittest.mock import patch

        # Do the ownership change and check on one connection. Rolling back
        # restores the original grants as well as the owner.
        engine = get_sqlalchemy_engine()
        with engine.connect() as connection:
            role = connection.scalar(text("SELECT current_user"))
            quoted = engine.dialect.identifier_preparer.quote(role)
            connection.exec_driver_sql("RESET ROLE")
            connection.exec_driver_sql(f"ALTER TABLE panels OWNER TO {quoted}")
            connection.exec_driver_sql(f"SET LOCAL ROLE {quoted}")
            with patch.object(engine, "connect", return_value=connection):
                with self.assertRaisesRegex(TenantIsolationError, "panels"):
                    verify_tenant_isolation(engine)

    def test_startup_check_refuses_unprotected_tables(self) -> None:
        verify_tenant_isolation(get_sqlalchemy_engine())
        with get_connection_pool().connection() as connection:
            connection.execute("ALTER TABLE things DISABLE ROW LEVEL SECURITY")
            connection.commit()
        try:
            with self.assertRaisesRegex(TenantIsolationError, "things"):
                verify_tenant_isolation(get_sqlalchemy_engine())
        finally:
            with get_connection_pool().connection() as connection:
                connection.execute("ALTER TABLE things ENABLE ROW LEVEL SECURITY")
                connection.commit()

    def test_startup_check_refuses_missing_changed_or_added_policies(self) -> None:
        damage = {
            ("group_management_delete", "group_members"): (
                "DROP POLICY group_management_delete ON group_members"
            ),
            ("tenant_isolation", "panel_data"): (
                "ALTER POLICY tenant_isolation ON panel_data USING (true)"
            ),
            ("thing_sharing", "thing_credentials"): (
                "ALTER POLICY thing_sharing ON thing_credentials WITH CHECK (true)"
            ),
            ("everyone", "panels"): "CREATE POLICY everyone ON panels USING (true)",
        }
        url = os.environ["WOTBOT_TEST_DATABASE_URL"]
        for (name, table), statement in damage.items():
            policy = f"{name} on {table}"
            with self.subTest(policy), psycopg.connect(url) as connection:
                connection.execute(statement)
                connection.commit()
                try:
                    with self.assertRaisesRegex(TenantIsolationError, f": {policy}\\."):
                        verify_tenant_isolation(get_sqlalchemy_engine())
                finally:
                    connection.execute(f"DROP POLICY IF EXISTS {name} ON {table}")
                    if name != "everyone":
                        connection.execute(_baseline(f"CREATE POLICY {name} ON public.{table} "))
                    connection.commit()
                verify_tenant_isolation(get_sqlalchemy_engine())

    def test_startup_check_refuses_missing_or_changed_functions(self) -> None:
        signature = "wotbot_administers_thing(of_tenant text, of_thing text)"
        yes = f"CREATE OR REPLACE FUNCTION {signature} RETURNS boolean LANGUAGE sql STABLE STRICT "
        damage = (
            f"{yes} SECURITY DEFINER SET search_path = pg_catalog, pg_temp RETURN true",
            f"ALTER FUNCTION {signature} RESET ALL",
        )
        url = os.environ["WOTBOT_TEST_DATABASE_URL"]
        for statement in damage:
            with self.subTest(statement), psycopg.connect(url) as connection:
                connection.execute(statement)
                connection.commit()
                try:
                    with self.assertRaisesRegex(
                        TenantIsolationError, ": wotbot_administers_thing\\."
                    ):
                        verify_tenant_isolation(get_sqlalchemy_engine())
                finally:
                    connection.execute(
                        _baseline(f"CREATE FUNCTION public.{signature}").replace(
                            "CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1
                        )
                    )
                    connection.commit()
                verify_tenant_isolation(get_sqlalchemy_engine())


class DatabaseRoleTestCase(unittest.TestCase):
    """Two installations with logins of their own on one Postgres server."""

    NAMES = ("wotbot_test-first", "wotbot_test-second")

    def setUp(self) -> None:
        self._saved_env = {
            name: os.environ.get(name)
            for name in ("REGISTRY_DATABASE_URL", "SEARCH_VECTOR_DIMENSIONS")
        }
        self.server = make_url(os.environ["WOTBOT_TEST_DATABASE_URL"])
        self._drop()
        with self._connect(self.server) as connection:
            for name in self.NAMES:
                connection.execute(f"CREATE ROLE \"{name}\" LOGIN PASSWORD 'secret'")
                connection.execute(f'CREATE DATABASE "{name}"')
                # Not the owner of everything in its schema, and not allowed to
                # create roles: an administrator did what docs/administration/tenants.md says.
                connection.execute(f'CREATE ROLE "wotbot_app_{name}" NOLOGIN')
                connection.execute(f'GRANT "wotbot_app_{name}" TO "{name}"')
        for name in self.NAMES:
            with self._connect(self.server.set(database=name)) as connection:
                connection.execute("CREATE EXTENSION vector")
                connection.execute("CREATE TABLE of_another_app (id int)")
                connection.execute(f'GRANT CREATE ON SCHEMA public TO "{name}"')

    def tearDown(self) -> None:
        _close_cached_handles()
        for name, value in self._saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        get_settings.cache_clear()
        self._drop()

    @staticmethod
    def _connect(url):
        return psycopg.connect(
            url.set(drivername="postgresql").render_as_string(hide_password=False),
            autocommit=True,
        )

    def _login(self, name: str, database: str):
        return self.server.set(username=name, password="secret", database=database)

    def _drop(self) -> None:
        with self._connect(self.server) as connection:
            for name in self.NAMES:
                connection.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
                connection.execute(f'DROP ROLE IF EXISTS "{name}"')
                connection.execute(f'DROP ROLE IF EXISTS "wotbot_app_{name}"')

    def _install(self, name: str) -> None:
        _close_cached_handles()
        os.environ["REGISTRY_DATABASE_URL"] = self._login(name, name).render_as_string(
            hide_password=False
        )
        get_settings.cache_clear()
        init_db()

    def test_an_installation_cannot_act_as_the_role_of_another(self) -> None:
        for name in self.NAMES:
            self._install(name)
        first, second = self.NAMES
        with self._connect(self._login(first, second)) as connection:
            with self.assertRaisesRegex(psycopg.Error, "permission denied to set role"):
                connection.execute(f'SET ROLE "wotbot_app_{second}"')
            with self.assertRaisesRegex(psycopg.Error, "permission denied for table"):
                connection.execute("SELECT * FROM things")

    def test_embeddings_may_have_more_dimensions_than_an_index(self) -> None:
        os.environ["SEARCH_VECTOR_DIMENSIONS"] = "3072"
        self._install(self.NAMES[0])
        with self._connect(self.server.set(database=self.NAMES[0])) as connection:
            size = connection.execute(
                "SELECT atttypmod FROM pg_attribute "
                "WHERE attrelid = 'search_index_chunks'::regclass AND attname = 'embedding'"
            ).fetchone()[0]
        self.assertEqual(size, 3072)

    def test_migration_says_what_an_administrator_has_to_do(self) -> None:
        name = self.NAMES[0]
        with self._connect(self.server) as connection:
            connection.execute(f'DROP ROLE "wotbot_app_{name}"')
        with self.assertRaisesRegex(
            DBAPIError, f'CREATE ROLE "wotbot_app_{name}" NOLOGIN; GRANT .* TO "{name}"'
        ):
            self._install(name)
