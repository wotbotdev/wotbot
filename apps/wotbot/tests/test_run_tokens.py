"""Code the agent runs reaches devices only as whoever runs it, while it runs."""

from __future__ import annotations

import os
import unittest
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.tenant_helpers import reset_tenants
from wotbot.api.wot_runtime import router as runtime_router
from wotbot.catalog.router import router as catalog_router
from wotbot.auth.actor import OPERATOR, Actor
from wotbot.auth.run_tokens import RunToken, RunTokens, resolve_run_token
from wotbot.catalog.sharing import Share, replace_shares
from wotbot.catalog.store import create_thing
from wotbot.clients.wot_runtime import WotRuntimeClient
from wotbot.core.config import get_settings
from wotbot.core.database import (
    get_connection_pool,
    get_session_factory,
    get_sqlalchemy_engine,
    init_db,
)
from wotbot.core.scopes import ROLE_SCOPES
from wotbot.core.time import utc_now
from wotbot.tenants import tenant_scope
from wotbot.tenants.store import create_tenant

pytestmark = pytest.mark.skipif(
    not os.getenv("WOTBOT_TEST_DATABASE_URL"),
    reason="WOTBOT_TEST_DATABASE_URL is required for Postgres run token tests",
)

MEMBER = Actor(scopes=frozenset(ROLE_SCOPES["member"]), user_id="u-member")
ADMIN = Actor(scopes=frozenset(ROLE_SCOPES["admin"]), user_id="u-admin")
_OK = {"ok": True, "result": {"payload": {"kind": "inline", "data": 1}}}


def _close_cached_handles() -> None:
    if get_connection_pool.cache_info().currsize:
        get_connection_pool().close()
    get_connection_pool.cache_clear()
    get_session_factory.cache_clear()
    if get_sqlalchemy_engine.cache_info().currsize:
        get_sqlalchemy_engine().dispose()
    get_sqlalchemy_engine.cache_clear()


def _reset() -> None:
    with get_connection_pool().connection() as connection:
        reset_tenants(connection)
        connection.commit()


class RunTokensTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._saved_url = os.environ.get("REGISTRY_DATABASE_URL")
        os.environ["REGISTRY_DATABASE_URL"] = os.environ["WOTBOT_TEST_DATABASE_URL"]
        get_settings.cache_clear()
        _close_cached_handles()
        init_db()
        _reset()
        self.sessions = get_session_factory()
        with self.sessions() as session:
            for tenant_id in ("alpha", "beta"):
                create_tenant(session, tenant_id=tenant_id, title=tenant_id.title())
            session.commit()
        for tenant_id, thing_id in (("alpha", "urn:alpha:lamp"), ("beta", "urn:beta:lamp")):
            with tenant_scope(tenant_id), self.sessions() as session:
                create_thing(
                    session,
                    {
                        "@context": "https://www.w3.org/2022/wot/td/v1.1",
                        "id": thing_id,
                        "title": "Lamp",
                        "securityDefinitions": {"nosec_sc": {"scheme": "nosec"}},
                        "security": "nosec_sc",
                    },
                )
                # Readable by everyone in the tenant (members need a share).
                replace_shares(session, thing_id, [Share(None, "view")], created_by=None)
                session.commit()
        self.tokens = RunTokens(self.sessions)
        app = FastAPI()
        app.include_router(runtime_router)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        _reset()
        _close_cached_handles()
        if self._saved_url is None:
            os.environ.pop("REGISTRY_DATABASE_URL", None)
        else:
            os.environ["REGISTRY_DATABASE_URL"] = self._saved_url
        get_settings.cache_clear()

    def _post(self, token: str, path: str, body: dict) -> int:
        with patch.object(WotRuntimeClient, "_request", AsyncMock(return_value=_OK)):
            response = self.client.post(
                f"/api/wot/runtime/{path}", headers={"Authorization": f"Bearer {token}"}, json=body
            )
        return response.status_code

    def test_tokens_carry_the_tenant_and_only_the_device_rights_of_their_actor(self) -> None:
        token = self.tokens.issue(OPERATOR, "alpha", ttl=timedelta(minutes=5))
        with self.sessions() as session:
            principal = resolve_run_token(session, token)
        self.assertEqual(principal.tenant_id, "alpha")
        # Not the operator's other rights (credentials, keys, platform management).
        self.assertEqual(set(principal.scopes), {"things:read", "things:operate", "things:write"})

        member = self.tokens.issue(MEMBER, "alpha", ttl=timedelta(minutes=5))
        with self.sessions() as session:
            principal = resolve_run_token(session, member)
        self.assertEqual(principal.scopes, ["things:operate", "things:read"])
        self.assertEqual(principal.account_id, MEMBER.user_id)

    def test_device_calls_follow_the_tenant_and_rights_of_the_token(self) -> None:
        read = {"thing_id": "urn:alpha:lamp", "property_name": "on"}
        toggle = {"thing_id": "urn:alpha:lamp", "action_name": "toggle"}
        member = self.tokens.issue(MEMBER, "alpha", ttl=timedelta(minutes=5))
        admin = self.tokens.issue(ADMIN, "alpha", ttl=timedelta(minutes=5))

        self.assertEqual(self._post(member, "read-property", read), 200)
        self.assertEqual(self._post(member, "invoke-action", toggle), 403)
        self.assertEqual(self._post(admin, "invoke-action", toggle), 200)
        # Another tenant's Thing does not exist for this code.
        other = {"thing_id": "urn:beta:lamp", "action_name": "toggle"}
        self.assertEqual(self._post(admin, "invoke-action", other), 404)

    def test_manager_visibility_does_not_grant_device_operations(self) -> None:
        with tenant_scope("alpha"), self.sessions.begin() as session:
            replace_shares(session, "urn:alpha:lamp", [], created_by=None)
        for scope in ("things:delete", "credentials:read", "credentials:write"):
            actor = Actor(scopes=frozenset({"agent:invoke", "things:read", scope}))
            token = self.tokens.issue(actor, "alpha", ttl=timedelta(minutes=5))
            with self.sessions() as session:
                self.assertEqual(resolve_run_token(session, token).scopes, ["things:read"])
            read = {"thing_id": "urn:alpha:lamp", "property_name": "on"}
            invoke = {"thing_id": "urn:alpha:lamp", "action_name": "toggle"}
            self.assertEqual(self._post(token, "read-property", read), 200)
            self.assertEqual(self._post(token, "invoke-action", invoke), 403)

    def test_tokens_work_only_for_device_calls(self) -> None:
        # Code run for an admin may operate devices, not change the catalog or its sharing.
        admin = self.tokens.issue(ADMIN, "alpha", ttl=timedelta(minutes=5))
        headers = {"Authorization": f"Bearer {admin}"}
        app = FastAPI()
        app.include_router(runtime_router)
        app.include_router(catalog_router)
        client = TestClient(app)
        shares = client.put(
            "/api/thing-shares/urn:alpha:lamp",
            headers=headers,
            json={"shares": [{"level": "use"}]},
        )
        self.assertEqual(shares.status_code, 401)
        self.assertEqual(client.get("/api/things", headers=headers).status_code, 401)
        read = {"thing_id": "urn:alpha:lamp", "property_name": "on"}
        self.assertEqual(self._post(admin, "read-property", read), 200)

    def test_tokens_stop_working_when_revoked_or_expired(self) -> None:
        read = {"thing_id": "urn:alpha:lamp", "property_name": "on"}
        token = self.tokens.issue(ADMIN, "alpha", ttl=timedelta(minutes=5))
        self.tokens.revoke(token)
        self.assertEqual(self._post(token, "read-property", read), 401)

        expired = self.tokens.issue(ADMIN, "alpha", ttl=timedelta(minutes=5))
        with self.sessions() as session:
            for row in session.query(RunToken):
                row.expires_at = utc_now() - timedelta(seconds=1)
            session.commit()
        self.assertEqual(self._post(expired, "read-property", read), 401)
