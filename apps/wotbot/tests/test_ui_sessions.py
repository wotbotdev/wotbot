"""Sessions of signed-in users reach the UI-facing routes until they end."""

from __future__ import annotations

import os
import unittest
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.tenant_helpers import reset_tenants
from wotbot.core.config import get_settings
from wotbot.core.config_router import router as config_router
from wotbot.core.database import (
    get_connection_pool,
    get_session_factory,
    get_sqlalchemy_engine,
    init_db,
)
from wotbot.tenants import tenant_scope
from wotbot.tenants.store import create_tenant
from wotbot.users.store import create_session, create_user, delete_session

pytestmark = pytest.mark.skipif(
    not os.getenv("WOTBOT_TEST_DATABASE_URL"),
    reason="WOTBOT_TEST_DATABASE_URL is required for Postgres session tests",
)


def _close_cached_handles() -> None:
    if get_connection_pool.cache_info().currsize:
        get_connection_pool().close()
    get_connection_pool.cache_clear()
    get_session_factory.cache_clear()
    if get_sqlalchemy_engine.cache_info().currsize:
        get_sqlalchemy_engine().dispose()
    get_sqlalchemy_engine.cache_clear()


class UiSessionsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._saved_url = os.environ.get("REGISTRY_DATABASE_URL")
        self._saved_admins = os.environ.get("PLATFORM_ADMIN_EMAILS")
        os.environ["REGISTRY_DATABASE_URL"] = os.environ["WOTBOT_TEST_DATABASE_URL"]
        # Platform admins count as such only while listed here.
        os.environ["PLATFORM_ADMIN_EMAILS"] = "root@example.org"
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

        app = FastAPI()
        app.include_router(config_router)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        _close_cached_handles()
        if self._saved_url is None:
            os.environ.pop("REGISTRY_DATABASE_URL", None)
        else:
            os.environ["REGISTRY_DATABASE_URL"] = self._saved_url
        if self._saved_admins is None:
            os.environ.pop("PLATFORM_ADMIN_EMAILS", None)
        else:
            os.environ["PLATFORM_ADMIN_EMAILS"] = self._saved_admins
        get_settings.cache_clear()

    def _signed_in(self, tenant_id: str, email: str, role: str = "member") -> dict[str, str]:
        with tenant_scope(tenant_id), self.sessions() as session:
            account = create_user(session, email=email, role=role)
            token, _ = create_session(session, account.id, ttl=timedelta(hours=1))
            session.commit()
        return {"Authorization": f"Bearer {token}"}

    def test_ended_sessions_are_refused(self) -> None:
        mia = self._signed_in("alpha", "mia@example.org")
        with self.sessions() as session:
            delete_session(session, mia["Authorization"][7:])
            session.commit()
        self.assertEqual(self.client.get("/api/config", headers=mia).status_code, 401)

    def test_the_configuration_report_needs_platform_rights(self) -> None:
        admin = self._signed_in("alpha", "ada@example.org", "admin")
        self.assertEqual(self.client.get("/api/config", headers=admin).status_code, 403)
