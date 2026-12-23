"""OIDC sign-in against a fake provider, on Postgres."""

from __future__ import annotations

import json
import os
import secrets
import time
import unittest
from collections.abc import Callable
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm
from sqlalchemy import update

from tests.tenant_helpers import reset_tenants
from wotbot.auth.router import router as me_router
from wotbot.core.config import get_settings
from wotbot.core.database import (
    get_connection_pool,
    get_session_factory,
    get_sqlalchemy_engine,
    init_db,
)
from wotbot.tenants import all_tenants_scope, tenant_scope
from wotbot.tenants.store import create_tenant
from wotbot.users.auth_router import router as auth_router
from wotbot.users.models import UserAccount
from wotbot.users.oidc import OidcClient, code_challenge
from wotbot.users.store import create_user

pytestmark = pytest.mark.skipif(
    not os.getenv("WOTBOT_TEST_DATABASE_URL"),
    reason="WOTBOT_TEST_DATABASE_URL is required for Postgres sign-in tests",
)

ISSUER = "https://idp.example.org/realms/test"
CLIENT_ID = "wotbot-ui"
CLIENT_SECRET = "client-secret"
_ENV = {
    "WOTBOT_AUTH_MODE": "oidc",
    "OIDC_ISSUER": ISSUER,
    "OIDC_INTERNAL_ISSUER_URL": "",
    "OIDC_TRUST_EMAIL": "false",
    "OIDC_CLIENT_ID": CLIENT_ID,
    "OIDC_CLIENT_SECRET": CLIENT_SECRET,
    "PLATFORM_ADMIN_EMAILS": "root@example.org",
    "PUBLIC_UI_ORIGIN": "https://ui.example.org",
}


def _close_cached_handles() -> None:
    if get_connection_pool.cache_info().currsize:
        get_connection_pool().close()
    get_connection_pool.cache_clear()
    get_session_factory.cache_clear()
    if get_sqlalchemy_engine.cache_info().currsize:
        get_sqlalchemy_engine().dispose()
    get_sqlalchemy_engine.cache_clear()


class FakeProvider:
    """Discovery, keys and a token endpoint that checks the PKCE verifier."""

    def __init__(self, issuer=ISSUER, callback="") -> None:
        self.issuer = issuer
        self.callback = callback
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.codes: dict[str, tuple[dict[str, Any], str]] = {}
        # Overrides for the next ID token: a different key, algorithm or secret.
        self.signing: dict[str, Any] = {}
        # More of the discovery document.
        self.metadata: dict[str, Any] = {}
        # Whether to issue refresh tokens. Each is good for one use; what the
        # provider says about the person then is in ``people`` by subject.
        self.refreshable = False
        self.refresh_tokens: dict[str, dict[str, Any]] = {}
        self.people: dict[str, dict[str, Any]] = {}
        self.refreshes = 0
        # Answers refresh requests instead, such as an error.
        self.on_refresh: Callable[[], httpx.Response | None] = lambda: None

    def handler(self, request: httpx.Request) -> httpx.Response:
        ISSUER = self.issuer
        url = str(request.url)
        if url == ISSUER + "/.well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": ISSUER + "/auth",
                    "token_endpoint": ISSUER + "/token",
                    "jwks_uri": ISSUER + "/jwks",
                    "end_session_endpoint": ISSUER + "/logout",
                    **self.metadata,
                },
            )
        if url == ISSUER + "/jwks":
            jwk = json.loads(RSAAlgorithm.to_jwk(self.key.public_key()))
            jwk.update(kid="k1", use="sig", alg="RS256")
            return httpx.Response(200, json={"keys": [jwk]})
        if url == ISSUER + "/token":
            form = parse_qs(request.content.decode())
            if form["grant_type"] == ["refresh_token"]:
                return self._refresh(form["refresh_token"][0])
            self.exchanged_redirect = form["redirect_uri"][0]
            claims, challenge = self.codes.pop(form["code"][0], (None, None))
            if claims is None or code_challenge(form["code_verifier"][0]) != challenge:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json=self._tokens(claims))
        return httpx.Response(404)

    def _tokens(self, claims: dict[str, Any]) -> dict[str, str]:
        tokens = {"id_token": self._sign(claims)}
        if self.refreshable:
            tokens["refresh_token"] = secrets.token_urlsafe(16)
            self.refresh_tokens[tokens["refresh_token"]] = claims
        return tokens

    def _refresh(self, token: str) -> httpx.Response:
        self.refreshes += 1
        answer = self.on_refresh()
        if answer is not None:
            return answer
        claims = self.refresh_tokens.pop(token, None)
        if claims is None:
            return httpx.Response(400, json={"error": "invalid_grant"})
        now = {key: value for key, value in claims.items() if key != "nonce"}
        return httpx.Response(200, json=self._tokens(now | self.people.get(claims["sub"], {})))

    def _sign(self, claims: dict[str, Any]) -> str:
        key = self.signing.get("key", self.key)
        algorithm = self.signing.get("algorithm", "RS256")
        return jwt.encode(claims, key, algorithm=algorithm, headers={"kid": "k1"})

    def authorize(
        self, authorization_url: str, *, origin="https://ui.example.org", **claims: Any
    ) -> tuple[str, str]:
        """Act as the user signing in; returns the code and state for the callback."""
        query = parse_qs(urlparse(authorization_url).query)
        assert query["redirect_uri"] == [origin + "/api/auth/callback" + self.callback]
        now = int(time.time())
        full = {
            "iss": self.issuer,
            "aud": CLIENT_ID,
            "iat": now,
            "exp": now + 300,
            "nonce": query["nonce"][0],
            **claims,
        }
        code = secrets.token_urlsafe(16)
        self.codes[code] = (full, query["code_challenge"][0])
        return code, query["state"][0]


class SignInCase(unittest.TestCase):
    """Tenant alpha signs in through the fake provider."""

    def setUp(self) -> None:
        names = ("REGISTRY_DATABASE_URL", *_ENV)
        self._saved_env = {name: os.environ.get(name) for name in names}
        os.environ["REGISTRY_DATABASE_URL"] = os.environ["WOTBOT_TEST_DATABASE_URL"]
        os.environ.update(_ENV)
        get_settings.cache_clear()
        _close_cached_handles()
        init_db()
        with get_connection_pool().connection() as connection:
            reset_tenants(connection)
            connection.commit()
        self.sessions = get_session_factory()
        with self.sessions() as session:
            create_tenant(session, tenant_id="alpha", title="Alpha", oidc_provider="legacy")
            session.commit()
        self.provider = FakeProvider()
        app = FastAPI()
        from wotbot.tenants.router import router as tenants_router
        from wotbot.users.router import router as users_router

        for router in (auth_router, me_router, tenants_router, users_router):
            app.include_router(router)
        factory = patch(
            "wotbot.users.providers.OidcClient",
            side_effect=lambda settings, **kw: OidcClient(
                settings, transport=httpx.MockTransport(self.provider.handler), **kw
            ),
        )
        factory.start()
        self.addCleanup(factory.stop)
        self.destination = {"context": "tenant", "tenant_id": "alpha"}
        self.client = TestClient(app)

    def tearDown(self) -> None:
        _close_cached_handles()
        for name, value in self._saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        get_settings.cache_clear()

    # -- helpers -------------------------------------------------------------------

    def _invite(self, tenant_id: str, email: str, role: str = "member") -> str:
        with tenant_scope(tenant_id), self.sessions() as session:
            row = create_user(session, email=email, role=role)
            session.commit()
            return row.id

    def _begin(self, return_to: str = "/") -> str:
        started = self.client.post(
            "/api/auth/login", json={**self.destination, "return_to": return_to}
        )
        self.assertEqual(started.status_code, 200, started.text)
        return started.json()["authorization_url"]

    def _sign_in(self, **claims: Any) -> httpx.Response:
        code, state = self.provider.authorize(self._begin(), **claims)
        return self.client.post("/api/auth/callback", json={"code": code, "state": state})

    def _me(self, response: httpx.Response) -> dict[str, Any]:
        self.assertEqual(response.status_code, 200, response.text)
        token = response.json()["session_token"]
        me = self.client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(me.status_code, 200, me.text)
        return me.json()


class LoginTestCase(SignInCase):
    def test_customer_origin_binds_login_session_and_logout(self):
        import hashlib
        import hmac
        from pathlib import Path
        from tempfile import TemporaryDirectory

        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "routes.yaml"
        path.write_text(
            "domains: {a.example.org: alpha, b.example.org: alpha}\nproxy_domains: [proxy.example.org]"
        )
        settings = get_settings()
        settings.wotbot_tenant_routing_file = str(path)
        settings.internal_api_key = "test-internal"
        self.client.app.state.settings = settings
        self._invite("alpha", "ada@example.org")
        origin = "https://a.example.org"
        alias = "https://b.example.org"
        internal = {"Authorization": "Bearer test-internal"}
        self.assertEqual(self.client.get("/api/auth/routing").status_code, 401)
        self.assertEqual(
            self.client.get("/api/auth/routing", headers=internal).json()["domains"][origin],
            "alpha",
        )

        def route(host, tenant="alpha"):
            return {"X-WoTBot-UI-Origin": host, "X-WoTBot-UI-Tenant": tenant}

        def login():
            started = self.client.post(
                "/api/auth/login", json=self.destination, headers={**internal, **route(origin)}
            )
            self.assertEqual(started.status_code, 200)
            code, state = self.provider.authorize(
                started.json()["authorization_url"],
                origin=origin,
                email="ada@example.org",
                sub="ada",
                email_verified=True,
            )
            return {"code": code, "state": state}

        for destination in [{"context": "platform"}, {"context": "tenant", "tenant_id": "other"}]:
            self.assertEqual(
                self.client.post(
                    "/api/auth/login", json=destination, headers={**internal, **route(origin)}
                ).status_code,
                403,
            )
        attempt = login()
        self.assertEqual(
            self.client.post(
                "/api/auth/callback", json=attempt, headers={**internal, **route(alias)}
            ).status_code,
            400,
        )
        self.assertIn(attempt["code"], self.provider.codes)
        result = self.client.post(
            "/api/auth/callback", json=login(), headers={**internal, **route(origin)}
        )
        token = result.json()["session_token"]
        self.assertEqual(self.provider.exchanged_redirect, origin + "/api/auth/callback")

        def signed(host):
            signature = hmac.new(
                b"test-internal", f"{host}\nalpha\n{token}".encode(), hashlib.sha256
            ).hexdigest()
            return {
                **route(host),
                "Authorization": "Bearer " + token,
                "X-WoTBot-UI-Signature": signature,
            }

        self.assertEqual(self.client.get("/api/me", headers=signed(alias)).status_code, 401)
        self.assertEqual(
            self.client.get("/api/me", headers={**signed(alias), **route(origin)}).status_code, 403
        )
        self.assertEqual(
            self.client.get("/api/me", headers={"Authorization": "Bearer " + token}).status_code,
            403,
        )
        self.assertIsNone(
            self.client.post("/api/auth/logout", headers=signed(alias)).json()["logout_url"]
        )
        self.assertEqual(self.client.get("/api/me", headers=signed(origin)).status_code, 200)
        logout = self.client.post("/api/auth/logout", headers=signed(origin)).json()["logout_url"]
        self.assertEqual(
            parse_qs(urlparse(logout).query)["post_logout_redirect_uri"],
            [origin + "/login?signedOut=1"],
        )
        self.assertEqual(self.client.get("/api/me", headers=signed(origin)).status_code, 401)

    def test_shared_provider_isolates_invitations_and_bound_identities(self):
        claims = {"sub": "mia", "email": "mia@example.org", "email_verified": True}
        self._invite("alpha", claims["email"])
        a = self._me(self._sign_in(**claims))
        with self.sessions() as session:
            create_tenant(session, tenant_id="other", title="Other", oidc_provider="legacy")
            session.commit()
        self.destination = {"context": "tenant", "tenant_id": "other"}
        self.assertEqual(self._sign_in(**claims).status_code, 403)
        self._invite("other", claims["email"])
        b = self._me(self._sign_in(**claims))
        self.assertNotEqual(a["user_id"], b["user_id"])
        self.assertEqual(b["tenant_id"], "other")
        self.assertEqual(
            self._sign_in(sub="root", email="root@example.org", email_verified=True).status_code,
            403,
        )
        self.destination = {"context": "platform"}
        self.assertEqual(self._sign_in(**claims).status_code, 403)

    def test_provider_change_and_explicit_relink(self):
        import tempfile
        from pathlib import Path

        from wotbot.users.providers import registry

        self.destination = {"context": "platform"}
        root = self._sign_in(sub="root", email="root@example.org", email_verified=True)
        headers = {"Authorization": "Bearer " + root.json()["session_token"]}
        self.destination = {"context": "tenant", "tenant_id": "alpha"}
        self._invite("alpha", "ada@example.org", "admin")
        claims = {"sub": "same-id", "email": "ada@example.org", "email_verified": True}
        old = self._sign_in(**claims)
        old_id = self._me(old)["user_id"]
        url = self._begin()
        code, state = self.provider.authorize(url, **claims)
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "providers.yaml"
            config.write_text(
                "providers:\n  company:\n    issuer: https://company.example.org\n    client_id: wotbot-ui\n"
            )
            with patch.dict(os.environ, {"WOTBOT_OIDC_PROVIDERS_FILE": str(config)}):
                get_settings.cache_clear()
                other = FakeProvider("https://company.example.org", "/company")
                registry()["company"] = OidcClient(
                    get_settings().model_copy(update={"oidc_issuer": other.issuer}),
                    provider_id="company",
                    transport=httpx.MockTransport(other.handler),
                )
                response = self.client.get("/api/platform/auth-providers", headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(CLIENT_SECRET, response.text)
                self.assertEqual(
                    self.client.post(
                        "/api/platform/auth-providers/company/test", headers=headers
                    ).status_code,
                    200,
                )
                probe = self.client.post(
                    "/api/platform/auth-providers/company/test?interactive=true", headers=headers
                ).json()

                def complete(url, provider="company"):
                    code, state = other.authorize(url, **claims)
                    return self.client.post(
                        "/api/auth/callback",
                        json={"code": code, "state": state, "provider_id": provider},
                    )

                result = complete(probe["authorization_url"])
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(
                    (result.json()["probe"], result.json()["provider_id"]), (True, "company")
                )
                self.assertNotIn("session_token", result.json())
                self.assertEqual(
                    self.client.post(
                        "/api/tenants", headers=headers, json={"id": "extra", "title": "Extra"}
                    ).status_code,
                    422,
                )
                from wotbot.users.oidc import OidcError

                with patch.object(
                    registry()["company"], "provider", side_effect=OidcError("offline")
                ):
                    self.assertEqual(
                        self.client.post(
                            "/api/platform/auth-providers/company/test", headers=headers
                        ).status_code,
                        502,
                    )
                    self.assertEqual(self._me(self._sign_in(**claims))["user_id"], old_id)
                response = self.client.patch(
                    "/api/tenants/alpha", headers=headers, json={"oidc_provider": "company"}
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(
                    self.client.get(
                        "/api/me",
                        headers={"Authorization": "Bearer " + old.json()["session_token"]},
                    ).status_code,
                    401,
                )
                self.assertEqual(
                    self.client.post(
                        "/api/auth/callback", json={"code": code, "state": state}
                    ).status_code,
                    400,
                )
                self.assertEqual(complete(self._begin(), "legacy").status_code, 400)
                self.assertEqual(complete(self._begin()).status_code, 403)
                self.assertEqual(
                    self.client.post(
                        f"/api/tenants/alpha/admins/{old_id}/reset-identity", headers=headers
                    ).status_code,
                    204,
                )
                self.assertEqual(self._me(complete(self._begin()))["user_id"], old_id)

    def test_member_relink_is_scoped_and_expires_old_session(self):
        admin_id = self._invite("alpha", "ada@example.org", "admin")
        admin = self._sign_in(sub="admin", email="ada@example.org", email_verified=True)
        headers = {"Authorization": "Bearer " + admin.json()["session_token"]}
        member_id = self._invite("alpha", "mia@example.org")
        member = self._sign_in(sub="mia", email="mia@example.org", email_verified=True)
        url = f"/api/users/{member_id}/reset-identity"
        previous = {"Authorization": "Bearer " + member.json()["session_token"]}
        code, state = self.provider.authorize(
            self._begin(), sub="new", email="mia@example.org", email_verified=True
        )
        self.assertEqual(self.client.post(url, headers=previous).status_code, 403)
        self.assertEqual(
            self.client.post(f"/api/users/{admin_id}/reset-identity", headers=headers).status_code,
            404,
        )
        self.assertEqual(self.client.post(url, headers=headers).status_code, 204)
        self.assertEqual(self.client.get("/api/me", headers=previous).status_code, 401)
        self.assertEqual(
            self.client.post("/api/auth/callback", json={"code": code, "state": state}).status_code,
            403,
        )
        new = self._sign_in(sub="new", email="mia@example.org", email_verified=True)
        self.assertEqual(self._me(new)["user_id"], member_id)

    def test_wrong_response_issuer_is_rejected_before_code_exchange(self):
        code, state = self.provider.authorize(self._begin(), sub="mia")
        denied = self.client.post(
            "/api/auth/callback",
            json={"code": code, "state": state, "issuer": "https://other.example.org"},
        )
        self.assertEqual(denied.status_code, 400)
        self.assertIn(code, self.provider.codes)

    def test_suspension_blocks_existing_sessions_and_new_sign_ins(self):
        from wotbot.tenants.store import update_tenant

        self._invite("alpha", "mia@example.org")
        claims = {"sub": "mia", "email": "mia@example.org", "email_verified": True}
        token = self._sign_in(**claims).json()["session_token"]
        with self.sessions() as session:
            update_tenant(session, "alpha", status="suspended")
            session.commit()
        self.assertEqual(
            self.client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).status_code,
            401,
        )
        self.assertEqual(
            self.client.post("/api/auth/login", json=self.destination).status_code, 403
        )

    def test_config_says_whether_sign_in_is_on(self) -> None:
        self.assertEqual(self.client.get("/api/auth/config").json(), {"login": "oidc"})
        os.environ["WOTBOT_AUTH_MODE"] = "development"
        get_settings.cache_clear()
        self.assertEqual(self.client.get("/api/auth/config").json(), {"login": "none"})
        self.assertEqual(
            self.client.post("/api/auth/login", json=self.destination).status_code, 404
        )

    def test_an_invited_user_signs_in_and_keeps_their_identity(self) -> None:
        user_id = self._invite("alpha", "mia@example.org")

        first = self._sign_in(sub="mia", email="Mia@Example.org", email_verified=True, name="Mia")
        me = self._me(first)
        self.assertEqual((me["user_id"], me["tenant_id"], me["role"]), (user_id, "alpha", "member"))
        self.assertEqual(me["preferred_username"], "Mia")

        # Later logins match the identity, even without an email claim.
        again = self._me(self._sign_in(sub="mia"))
        self.assertEqual(again["user_id"], user_id)

    def test_strangers_and_unverified_emails_are_refused(self) -> None:
        self._invite("alpha", "mia@example.org")
        stranger = self._sign_in(sub="eve", email="eve@example.org", email_verified=True)
        self.assertEqual(stranger.status_code, 403)
        unverified = self._sign_in(sub="eve", email="mia@example.org", email_verified=False)
        self.assertEqual(unverified.status_code, 403)

        self._me(self._sign_in(sub="mia", email="mia@example.org", email_verified=True))
        # Once bound, the invitation cannot be claimed by another identity.
        taken = self._sign_in(sub="eve", email="mia@example.org", email_verified=True)
        self.assertEqual(taken.status_code, 403)

    def test_providers_without_email_verified_can_be_trusted_explicitly(self) -> None:
        # Microsoft Entra ID sends an email but never email_verified.
        self._invite("alpha", "mia@example.org")
        refused = self._sign_in(sub="mia", email="mia@example.org")
        self.assertEqual(refused.status_code, 403)

        os.environ["OIDC_TRUST_EMAIL"] = "true"
        get_settings.cache_clear()
        try:
            me = self._me(self._sign_in(sub="mia", email="mia@example.org"))
        finally:
            os.environ.pop("OIDC_TRUST_EMAIL", None)
            get_settings.cache_clear()
        self.assertEqual((me["email"], me["tenant_id"]), ("mia@example.org", "alpha"))

    def test_platform_admins_come_from_configuration(self) -> None:
        self.destination = {"context": "platform"}
        me = self._me(self._sign_in(sub="root", email="root@example.org", email_verified=True))
        self.assertEqual((me["tenant_id"], me["role"]), (None, "platform_admin"))
        self.assertIn("platform:manage", me["scopes"])

        os.environ["PLATFORM_ADMIN_EMAILS"] = ""
        get_settings.cache_clear()
        self.assertEqual(self._sign_in(sub="root").status_code, 403)

    def test_deactivated_users_cannot_sign_in(self) -> None:
        self._invite("alpha", "mia@example.org")
        with all_tenants_scope(), self.sessions() as session:
            session.execute(update(UserAccount).values(is_active=False))
            session.commit()
        refused = self._sign_in(sub="mia", email="mia@example.org", email_verified=True)
        self.assertEqual(refused.status_code, 403)

    def test_a_login_attempt_works_once(self) -> None:
        self._invite("alpha", "mia@example.org")
        code, state = self.provider.authorize(
            self._begin(), sub="mia", email="mia@example.org", email_verified=True
        )
        self.assertEqual(
            self.client.post("/api/auth/callback", json={"code": code, "state": state}).status_code,
            200,
        )
        replayed = self.client.post("/api/auth/callback", json={"code": code, "state": state})
        self.assertEqual(replayed.status_code, 400)
        unknown = self.client.post("/api/auth/callback", json={"code": code, "state": "made-up"})
        self.assertEqual(unknown.status_code, 400)

    def test_forged_or_misdirected_id_tokens_are_refused(self) -> None:
        self._invite("alpha", "mia@example.org")
        identity = {"sub": "mia", "email": "mia@example.org", "email_verified": True}
        cases = {
            "wrong audience": {"aud": "another-client"},
            "wrong authorized party": {"azp": "another-client"},
            "wrong issuer": {"iss": "https://evil.example.org"},
            "expired": {"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200},
            "replayed nonce": {"nonce": "from-another-login"},
        }
        for label, override in cases.items():
            with self.subTest(label):
                self.assertEqual(self._sign_in(**identity, **override).status_code, 401)

        signers = {
            "unknown key": {"key": rsa.generate_private_key(public_exponent=65537, key_size=2048)},
            "client secret as HMAC key": {"key": CLIENT_SECRET, "algorithm": "HS256"},
        }
        for label, signing in signers.items():
            with self.subTest(label):
                self.provider.signing = signing
                self.assertEqual(self._sign_in(**identity).status_code, 401)
        self.provider.signing = {}
        self.assertEqual(self._sign_in(**identity).status_code, 200)

    def test_return_to_stays_on_the_site(self) -> None:
        for target in (
            "https://evil.example.org/",
            "//evil.example.org/",
            "/\\evil.example.org",
            "/\t/evil.example.org",
        ):
            with self.subTest(target):
                started = self.client.post(
                    "/api/auth/login", json={**self.destination, "return_to": target}
                )
                self.assertEqual(started.status_code, 422)
        self._invite("alpha", "mia@example.org")
        code, state = self.provider.authorize(
            self._begin("/things?q=lamp"), sub="mia", email="mia@example.org", email_verified=True
        )
        done = self.client.post("/api/auth/callback", json={"code": code, "state": state})
        self.assertEqual(done.json()["return_to"], "/things?q=lamp")

    def test_logout_ends_the_session(self) -> None:
        self._invite("alpha", "mia@example.org")
        signed_in = self._sign_in(sub="mia", email="mia@example.org", email_verified=True)
        bearer = {"Authorization": f"Bearer {signed_in.json()['session_token']}"}

        out = self.client.post("/api/auth/logout", headers=bearer)
        self.assertEqual(out.status_code, 200)
        logout_url = out.json()["logout_url"]
        self.assertTrue(logout_url.startswith(ISSUER + "/logout?client_id=wotbot-ui"))
        self.assertIn("post_logout_redirect_uri=https%3A%2F%2Fui.example.org%2Flogin", logout_url)
        self.assertEqual(self.client.get("/api/me", headers=bearer).status_code, 401)
