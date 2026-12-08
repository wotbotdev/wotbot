"""Postgres itself keeps tenants apart, also for SQL the ORM filter never sees."""

from __future__ import annotations

import os
import unittest

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DBAPIError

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
from wotbot.tenants import all_tenants_scope, tenant_scope
from wotbot.tenants.rls import APP_ROLE, TenantIsolationError, verify_tenant_isolation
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
            connection.execute(
                "TRUNCATE api_keys, things, discovery_source_credentials, discovery_sources, "
                "search_index_chunks, thing_credentials, users CASCADE"
            )
            connection.execute("DELETE FROM tenants WHERE id <> 'default'")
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
            self.assertEqual(connection.scalar(text("SELECT current_user")), APP_ROLE)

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
