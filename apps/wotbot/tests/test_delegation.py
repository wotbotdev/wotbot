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

    def test_an_older_token_cannot_undo_a_newer_login(self):
        now = int(time.time())
        admin = self.request(iat=now - 60, realm_roles=["chat", "manager"])
        key = authenticate(admin, agent=True).api_key_id
        login = self._sign_in(**self.claims | {"groups": []})
        self.assertEqual(login.json()["user"]["role"], "member")
        session = {"Authorization": "Bearer " + login.json()["session_token"]}
        # Still good for access, but with what the newer login left.
        self.assertNotIn("things:write", authenticate(admin, agent=True).scopes)
        with tenant_scope("host"), self.sessions() as db:
            self.assertEqual(list_groups(db)[0].members, [])
        # Nor does one from before the required role was granted end new sessions.
        with self.assertRaises(HTTPException):
            authenticate(self.request(iat=now - 60, realm_roles=[]), agent=True)
        self.assertEqual(self.client.get("/api/me", headers=session).status_code, 200)
        self.assertIsNotNone(get_agent_principal(key))
        # And once the role is gone, an older token does not let anyone back in.
        with self.assertRaises(HTTPException):
            authenticate(self.request(iat=now + 5, realm_roles=[]), agent=True)
        with self.assertRaises(HTTPException):
            authenticate(admin, agent=True)
        self.assertIsNone(get_agent_principal(key))

    def test_small_clock_differences_do_not_extend_tokens(self):
        now = int(time.time())
        authenticate(self.request(iat=now + 30), agent=True)
        for changes in ({"iat": now + 120}, {"exp": now - 5}):
            with self.subTest(changes=changes), self.assertRaises(HTTPException) as refused:
                authenticate(self.request(**changes), agent=True)
            self.assertEqual(refused.exception.status_code, 401)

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

    def test_host_can_share_things_for_those_who_manage_them(self):
        from sqlalchemy import update

        from tests.test_thing_sharing import _td
        from wotbot.catalog.models import Thing
        from wotbot.catalog.router import router
        from wotbot.catalog.sharing import Share, replace_shares
        from wotbot.catalog.store import create_thing

        self.client.app.include_router(router)
        thing = "urn:host:pump"
        with tenant_scope("host"), self.sessions.begin() as session:
            group = list_groups(session)[0].id
            create_thing(session, _td(thing))
            session.execute(update(Thing).where(Thing.id == thing).values(group_id=group))
            replace_shares(session, thing, [Share(None, "view", group)], created_by=None)
        body = {"shares": [{"group_id": group, "level": "use"}]}

        def call(method, groups, client=CLIENT_ID):
            req = self.request(azp=client, groups=groups)
            return self.client.request(
                method,
                "/api/thing-shares/" + thing,
                headers={"Authorization": req.headers["authorization"], "X-Delegated-Read": "1"},
                json=body if method == "PUT" else None,
            )

        self.assertEqual(call("PUT", ["/town"]).status_code, 403)
        # The agent's own client cannot share for the person.
        self.assertEqual(call("PUT", ["/town/admins"], "assistant").status_code, 403)
        self.assertEqual(call("GET", ["/town/admins"]).json()["shares"][0]["level"], "view")
        saved = call("PUT", ["/town/admins"])
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["shares"][0]["level"], "use")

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

    @patch("wotbot.views.embeds._client")
    def test_delegated_panels(self, client):
        from tests.test_thing_sharing import _td
        from wotbot.auth.actor import actor_for, actor_scope
        from wotbot.catalog.sharing import Share, replace_shares
        from wotbot.catalog.store import create_thing
        from wotbot.panels.router import router as panels_router
        from wotbot.panels.service import PanelService
        from wotbot.views.router import router as views_router
        from wotbot.views.service import resolve_view

        self.client.app.include_router(panels_router)
        self.client.app.include_router(views_router)
        get_settings().view_signing_key = "test-key"
        saved = {}
        cache = client.return_value
        cache.set.side_effect = lambda key, value, exat: saved.update({key: value})
        cache.get.side_effect = saved.get
        owner = authenticate(self.request(), agent=True)
        with tenant_scope("host"), self.sessions() as session:
            create_thing(session, _td("weather"))
            replace_shares(session, "weather", [Share(None, "use")], created_by=None)
            session.commit()
        with tenant_scope("host"), actor_scope(actor_for(owner)), self.sessions() as session:
            service = PanelService(session)
            panel_id = service.create_panel(
                title="Weather",
                html="<p>original</p>",
                capabilities=[
                    {
                        "thingId": "weather",
                        "ops": ["readProperty", "invokeAction"],
                        "affordances": ["current"],
                    }
                ],
                source_thread_id=None,
            )["id"]
        expiry = int(time.time()) + 90

        def headers(sub):
            return {
                **self.request(sub=sub, azp=CLIENT_ID, exp=expiry).headers,
                "X-Delegated-Read": "1",
            }

        def embed(sub="a", **kwargs):
            return self.client.post(
                "/api/panels/embed", headers=headers(sub), json={"panel_id": panel_id, **kwargs}
            )

        listing = self.client.get("/api/panels", headers=headers("a"))
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(set(listing.json()["items"][0]), {"id", "title", "updated_at", "manages"})
        self.assertIs(listing.json()["items"][0]["manages"], True)
        self.assertEqual(self.client.get("/api/panels", headers=headers("b")).json()["items"], [])
        self.assertEqual(embed("b").status_code, 404)
        opened = embed()
        self.assertEqual(opened.status_code, 200, opened.text)
        self.assertEqual(cache.set.call_args.kwargs["exat"], expiry)
        self.assertIn("no-store", opened.headers["cache-control"])
        token = opened.json()["token"]
        frame = {"Authorization": f"Bearer {token}"}
        metadata = self.client.get("/api/views/current", headers=frame)
        self.assertEqual(metadata.status_code, 200, metadata.text)
        panel = metadata.json()["panel"]
        self.assertFalse(panel["canOperate"])
        self.assertEqual(panel["capabilities"][0]["ops"], ["readProperty"])
        self.assertEqual(resolve_view(token).principal.scopes, ["things:read"])
        self.assertEqual(embed("b", token=token).status_code, 404)
        self.assertEqual(embed(token="arbitrary").status_code, 410)
        with tenant_scope("host"), actor_scope(actor_for(owner)), self.sessions() as session:
            PanelService(session).update_panel(panel_id, html="<p>updated</p>")
        self.assertEqual(embed(token=token).json()["token"], token)
        cache.expireat.assert_called_once()
        self.assertIn("<p>original</p>", self.client.get("/api/views/document", headers=frame).text)
        new = embed().json()["token"]
        self.assertEqual(resolve_view(new, document=True).render_payload[0], "<p>updated</p>")
        with patch.object(get_settings(), "view_signing_key", "rotated"):
            self.assertIsNone(resolve_view(new))
        with tenant_scope("host"), actor_scope(actor_for(owner)), self.sessions() as session:
            PanelService(session).delete_panel(panel_id)
        self.assertIsNone(resolve_view(new))
        self.assertEqual(embed(token=token).status_code, 404)
