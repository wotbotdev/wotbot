"""One subject across UI, read-only gateway and MCP. No sharing by email."""

import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from tests.test_login import CLIENT_ID, ISSUER, SignInCase, pytestmark  # noqa: F401
from wotbot.api_keys.store import revoke_api_key
from wotbot.auth.delegation import authenticate, provision
from wotbot.auth.providers import get_agent_principal, get_current_user
from wotbot.core.config import get_settings
from wotbot.tenants.context import tenant_scope
from wotbot.users.groups import list_groups


class DelegationTest(SignInCase):
    def setUp(self):
        super().setUp()
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "workspace.json"
        path.write_text(
            json.dumps(
                {
                    "tenant_id": "host",
                    "title": "Host",
                    "audience": "api",
                    "agent_client": "assistant",
                    "admin_role": "manager",
                    "required_role": "chat",
                    "groups": {"/town": "/town/admins"},
                    "tools": ["panel_search"],
                }
            )
        )
        settings = get_settings()
        settings.wotbot_delegation_file = str(path)
        settings.mcp_enabled = True
        provision()
        provision()
        self.destination["tenant_id"] = "host"
        self.claims = {
            "sub": "a",
            "tenant_id": "host",
            "groups": ["/town"],
            "realm_roles": ["chat"],
        }

    def request(self, **changes):
        now = int(time.time())
        claims = dict(
            iss=ISSUER,
            typ="Bearer",
            azp="assistant",
            aud="api",
            exp=now + 120,
            iat=now,
            **self.claims,
        )
        token = self.provider._sign(claims | changes)
        return SimpleNamespace(headers={"authorization": "Bearer " + token})

    def test_same_account_different_personal_owners(self):
        one = authenticate(self.request(), agent=True)
        other = authenticate(self.request(sub="b"), agent=True)
        self.assertNotEqual(one.api_key_id, other.api_key_id)
        self.assertNotEqual(one.account_id, other.account_id)
        self.assertNotIn("things:write", one.scopes)
        gateway = authenticate(self.request(azp=CLIENT_ID), agent=False)
        self.assertEqual(gateway.account_id, one.account_id)
        login = self._sign_in(**self.claims)
        self.assertEqual(login.status_code, 200, login.text)
        self.assertEqual(login.json()["user"]["id"], one.account_id)
        self.assertEqual(authenticate(self.request(), agent=True).api_key_id, one.api_key_id)
        with tenant_scope("host"), self.sessions() as session:
            self.assertTrue(revoke_api_key(session, one.api_key_id))
        with self.assertRaises(HTTPException):
            authenticate(self.request(), agent=True)
        self.assertIsNotNone(get_agent_principal(other.api_key_id))

    def test_groups_and_roles_follow_signed_claims(self):
        one = authenticate(self.request(realm_roles=["chat", "manager"]), agent=True)
        self.assertIn("things:write", one.scopes)
        with tenant_scope("host"), self.sessions() as session:
            self.assertEqual(list_groups(session)[0].members, [one.account_id])
        authenticate(self.request(groups=[]), agent=True)
        self.assertNotIn("things:write", get_agent_principal(one.api_key_id).scopes)
        with tenant_scope("host"), self.sessions() as session:
            self.assertEqual(list_groups(session)[0].members, [])

    def test_only_intended_access_tokens_and_routes(self):
        for changes in (
            {"azp": CLIENT_ID},
            {"tenant_id": "elsewhere"},
            {"aud": "other"},
            {"iss": "https://elsewhere.test"},
            {"exp": 1},
            {"typ": "ID"},
            {"realm_roles": ["manager"]},
            {"groups": "invalid"},
        ):
            with self.subTest(changes=changes), self.assertRaises(HTTPException):
                authenticate(self.request(**changes), agent=True)
        with self.assertRaises(HTTPException):
            authenticate(self.request(), agent=False)
        req = self.request(azp=CLIENT_ID)
        req.headers["X-Delegated-Read"] = "1"
        req.method = "POST"
        req.scope = {"route": SimpleNamespace(path="/api/wot/runtime/write-property")}
        with self.assertRaises(HTTPException):
            get_current_user(req)
        with (
            patch.object(self.provider, "signing", {"algorithm": "HS256", "key": "x" * 64}),
            self.assertRaises(HTTPException),
        ):
            authenticate(self.request(), agent=True)

    def test_loss_of_role_pauses_existing_key_but_wrong_tenant_cannot(self):
        owner = authenticate(self.request(), agent=True).api_key_id
        with self.assertRaises(HTTPException):
            authenticate(self.request(tenant_id="other", realm_roles=[]), agent=True)
        self.assertIsNotNone(get_agent_principal(owner))
        with self.assertRaises(HTTPException):
            authenticate(self.request(realm_roles=[]), agent=True)
        self.assertIsNone(get_agent_principal(owner))

    def test_gateway_obeys_municipal_shares(self):
        from tests.test_thing_sharing import _td
        from wotbot.catalog.router import router
        from wotbot.catalog.sharing import Share, replace_shares
        from wotbot.catalog.store import create_thing

        self.client.app.include_router(router)
        thing = "urn:host:sensor"
        with tenant_scope("host"), self.sessions.begin() as session:
            group = list_groups(session)[0]
            create_thing(session, _td(thing))
            replace_shares(session, thing, [Share(None, "view", group.id)], created_by=None)
        for groups, status in [(["/town"], 200), (["/elsewhere"], 404), (["/town/admins"], 200)]:
            req = self.request(azp=CLIENT_ID, groups=groups)
            headers = {"Authorization": req.headers["authorization"], "X-Delegated-Read": "1"}
            response = self.client.get("/api/things/" + thing, headers=headers)
            self.assertEqual(response.status_code, status, response.text)

    def test_static_tool_discovery_never_authorizes_invocation(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from wotbot.mcp.delegated import DelegatedMCP
        from wotbot.mcp.server import MCPToolRuntime

        settings = get_settings()
        settings.mcp_allowed_hosts = "testserver"
        mcp = DelegatedMCP(MCPToolRuntime(get_runtime=lambda: None), settings)
        app = FastAPI(lifespan=lambda app: mcp.lifespan())
        mcp.install(app)
        with TestClient(app) as client:

            def rpc(method, params, token=None):
                headers = {"accept": "application/json, text/event-stream"}
                if token:
                    headers["authorization"] = token
                request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
                return client.post(mcp.path, headers=headers, json=request).json()["result"]

            listed = rpc("tools/list", {})
            self.assertEqual([tool["name"] for tool in listed["tools"]], ["panel_search"])
            params = {"name": "panel_search", "arguments": {}}
            self.assertTrue(rpc("tools/call", params)["isError"])
            token = self.request().headers["authorization"]
            result = rpc("tools/call", params, token)
            self.assertFalse(result.get("isError"), result)
            self.assertTrue(rpc("tools/call", {"name": "ask_wotbot"}, token)["isError"])
