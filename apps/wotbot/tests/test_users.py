"""Users, roles, login sessions and user-owned API keys on Postgres."""

from __future__ import annotations

import os
import unittest
from datetime import timedelta
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update

from tests.tenant_helpers import reset_tenants
from wotbot.api_keys.models import ApiKey
from wotbot.api_keys.router import router as api_keys_router
from wotbot.api_keys.store import create_api_key
from wotbot.auth.router import router as me_router
from wotbot.catalog.router import router as things_router
from wotbot.catalog.sharing import Share, replace_shares
from wotbot.catalog.store import create_thing
from wotbot.core.config import get_settings
from wotbot.core.database import (
    get_connection_pool,
    get_session_factory,
    get_sqlalchemy_engine,
    init_db,
)
from wotbot.core.scopes import ROLE_SCOPES
from wotbot.tenants import all_tenants_scope, tenant_scope
from wotbot.tenants.router import router as tenants_router
from wotbot.tenants.store import TenantNotEmptyError, create_tenant, delete_tenant
from wotbot.users.models import UserAccount, UserSession
from wotbot.users.router import router as users_router
from wotbot.users.store import create_session, create_user, delete_session

pytestmark = pytest.mark.skipif(
    not os.getenv("WOTBOT_TEST_DATABASE_URL"),
    reason="WOTBOT_TEST_DATABASE_URL is required for Postgres user tests",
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


class UsersTestCase(unittest.TestCase):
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
                # Readable by everyone in the tenant (members need a share).
                replace_shares(
                    session, f"urn:test:{tenant_id}-lamp", [Share(None, "view")], created_by=None
                )
                session.commit()
        app = FastAPI()
        for router in (things_router, me_router, tenants_router, api_keys_router, users_router):
            app.include_router(router)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        _close_cached_handles()
        if self._saved_url is None:
            os.environ.pop("REGISTRY_DATABASE_URL", None)
        else:
            os.environ["REGISTRY_DATABASE_URL"] = self._saved_url
        get_settings.cache_clear()

    # -- helpers -----------------------------------------------------------------

    def _user(self, tenant_id: str, email: str, role: str = "member") -> str:
        with tenant_scope(tenant_id), self.sessions() as session:
            row = create_user(session, email=email, role=role)
            session.commit()
            return row.id

    def _login(self, user_id: str, ttl: timedelta = timedelta(hours=1)) -> dict[str, str]:
        with self.sessions() as session:
            token, _ = create_session(session, user_id, ttl=ttl)
            session.commit()
        return {"Authorization": f"Bearer {token}"}

    def _thing_ids(self, headers: dict[str, str]) -> list[str]:
        response = self.client.get("/api/things", headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        return sorted(item["id"] for item in response.json()["items"])

    # -- sessions ----------------------------------------------------------------

    def test_a_session_acts_as_its_user_in_their_tenant(self) -> None:
        member = self._login(self._user("alpha", "Mia@Example.org"))

        me = self.client.get("/api/me", headers=member).json()
        self.assertEqual(me["email"], "mia@example.org")
        self.assertEqual(
            (me["tenant_id"], me["role"], me["auth_type"]), ("alpha", "member", "session")
        )
        self.assertEqual(me["scopes"], list(ROLE_SCOPES["member"]))
        self.assertEqual(self._thing_ids(member), ["urn:test:alpha-lamp"])
        self.assertEqual(self.client.get("/api/keys", headers=member).status_code, 403)
        selected = self.client.get("/api/things", headers={**member, "X-WoTBot-Tenant": "beta"})
        self.assertEqual(selected.status_code, 403)

    def _platform_admins(self, emails: str):
        get_settings.cache_clear()
        return patch.dict(os.environ, {"PLATFORM_ADMIN_EMAILS": emails})

    def test_platform_admins_manage_administrators_without_workspace_access(self):
        with self._platform_admins("root@example.org"):
            admin = self._login(self._user("default", "root@example.org", "platform_admin"))
            me = self.client.get("/api/me", headers=admin).json()
            self.assertEqual(
                (me["context"], me["tenant_id"], me["scopes"]),
                ("platform", None, ["platform:manage"]),
            )
            for path in ("/api/users", "/api/things", "/api/tenant", "/api/keys"):
                for headers in (admin, {**admin, "X-WoTBot-Tenant": "beta"}):
                    self.assertEqual(self.client.get(path, headers=headers).status_code, 403)
            created = self.client.post(
                "/api/tenants",
                headers=admin,
                json={"id": "gamma", "title": "Gamma", "administrator": {"email": "g@example.org"}},
            )
            self.assertEqual(created.status_code, 201, created.text)
            path = "/api/tenants/gamma/admins"
            member = self._user("gamma", "mia@example.org")
            items = self.client.get(path, headers=admin).json()["items"]
            self.assertEqual([u["email"] for u in items], ["g@example.org"])
            first = items[0]["id"]
            tenant_admin = self._login(first)
            self.assertEqual(self.client.get(path, headers=tenant_admin).status_code, 403)
            self.assertEqual(
                self.client.delete(path + "/" + member, headers=admin).status_code, 404
            )
            self.assertEqual(
                self.client.delete("/api/tenants/beta/admins/" + first, headers=admin).status_code,
                404,
            )
            self.assertEqual(
                self.client.patch(
                    path + "/" + first, headers=admin, json={"is_active": False}
                ).status_code,
                200,
            )
            self.assertEqual(self.client.get("/api/me", headers=tenant_admin).status_code, 401)
            self.assertEqual(self.client.delete(path + "/" + first, headers=admin).status_code, 204)
            entries = self.client.get(
                "/api/platform/audit-logs?tenant_id=gamma", headers=admin
            ).json()["items"]
            self.assertTrue(
                {
                    "tenant.create",
                    "admin.create",
                    "admin.deactivate",
                    "admin.delete",
                    "platform.access",
                }
                <= {r["action"] for r in entries}
            )
        get_settings.cache_clear()

    def test_development_selection_needs_a_distinct_internal_credential_and_no_login(self):
        from types import SimpleNamespace

        settings = SimpleNamespace(internal_api_key="internal-only", sign_in_enabled=False)
        self.client.app.state.settings = settings
        with self.sessions() as session:
            _, root = create_api_key(
                session, "root", "platform", ["platform:manage"], tenant_id=None
            )
        headers = {"Authorization": "Bearer internal-only"}
        workspace = {**headers, "X-WoTBot-Development": "workspace", "X-WoTBot-Tenant": "alpha"}
        body = {"tenant_id": "alpha"}
        self.assertEqual(self.client.post("/api/development/enter", json=body).status_code, 401)
        self.assertEqual(
            self.client.post("/api/development/enter", headers=headers, json=body).status_code, 200
        )
        me = self.client.get("/api/me", headers=workspace).json()
        self.assertEqual(
            (me["context"], me["tenant_id"], me["tenant_title"]), ("tenant", "alpha", "Alpha")
        )
        self.assertNotIn("platform:manage", me["scopes"])
        self.assertEqual(self.client.get("/api/tenants", headers=workspace).status_code, 403)
        self.assertEqual(
            self.client.get(
                "/api/things", headers={**workspace, "Authorization": "Bearer " + root}
            ).status_code,
            401,
        )
        self.assertEqual(
            self.client.post("/api/development/leave", headers=headers, json=body).status_code, 200
        )
        settings.sign_in_enabled = True
        self.assertEqual(self.client.get("/api/me", headers=workspace).status_code, 403)
        self.assertEqual(
            self.client.post("/api/development/enter", headers=headers, json=body).status_code, 403
        )

    def test_reserving_a_platform_address_rolls_back_tenant_creation(self):
        with self._platform_admins("root@example.org"):
            admin = self._login(self._user("default", "root@example.org", "platform_admin"))
            result = self.client.post(
                "/api/tenants",
                headers=admin,
                json={
                    "id": "gamma",
                    "title": "Gamma",
                    "administrator": {"email": "root@example.org"},
                },
            )
            self.assertEqual(result.status_code, 409)
            self.assertEqual(self.client.get("/api/tenants/gamma", headers=admin).status_code, 404)
            self.assertEqual(
                self.client.get("/api/platform/audit-logs?tenant_id=gamma", headers=admin).json()[
                    "items"
                ],
                [],
            )
        get_settings.cache_clear()

    def test_platform_admins_lose_their_rights_once_unlisted(self) -> None:
        # Without waiting for their next sign-in: their sessions and keys at once.
        with self._platform_admins("root@example.org"):
            get_settings.cache_clear()
            root = self._login(self._user("default", "root@example.org", "platform_admin"))
            created = self.client.post("/api/platform/keys", headers=root, json={"name": "ops"})
            self.assertEqual(created.status_code, 201, created.text)
            key = {"Authorization": f"Bearer {created.json()['raw_key']}"}
            self.assertIn(
                "platform:manage", self.client.get("/api/me", headers=key).json()["scopes"]
            )
        with self._platform_admins(""):
            get_settings.cache_clear()
            for caller in (root, key):
                self.assertEqual(self.client.get("/api/me", headers=caller).status_code, 401)
            self.assertEqual(
                self.client.get(
                    "/api/things", headers={**root, "X-WoTBot-Tenant": "beta"}
                ).status_code,
                401,
            )
        get_settings.cache_clear()

    def test_sessions_end_on_logout_expiry_and_deactivation(self) -> None:
        user_id = self._user("alpha", "mia@example.org")
        logged_out = self._login(user_id)
        with self.sessions() as session:
            self.assertTrue(delete_session(session, logged_out["Authorization"][7:]))
            session.commit()
        self.assertEqual(self.client.get("/api/me", headers=logged_out).status_code, 401)

        expired = self._login(user_id, ttl=timedelta(seconds=-1))
        self.assertEqual(self.client.get("/api/me", headers=expired).status_code, 401)

        active = self._login(user_id)
        with all_tenants_scope(), self.sessions() as session:
            session.execute(update(UserAccount).values(is_active=False))
            session.commit()
        self.assertEqual(self.client.get("/api/me", headers=active).status_code, 401)

    # -- user management -----------------------------------------------------------

    def test_admins_manage_the_users_of_their_own_tenant(self) -> None:
        admin = self._login(self._user("alpha", "ada@example.org", "admin"))
        beta_user = self._user("beta", "bob@example.org")

        created = self.client.post(
            "/api/users", headers=admin, json={"email": " Mia@Example.org ", "role": "member"}
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(
            (created.json()["email"], created.json()["tenant_id"], created.json()["signed_in"]),
            ("mia@example.org", "alpha", False),
        )
        listed = self.client.get("/api/users", headers=admin).json()["items"]
        self.assertEqual([item["email"] for item in listed], ["ada@example.org", "mia@example.org"])

        promoted = self.client.patch(
            f"/api/users/{created.json()['id']}", headers=admin, json={"role": "admin"}
        )
        self.assertEqual(promoted.json()["role"], "admin")

        # Another tenant's user is invisible, but the same address may join this tenant.
        self.assertEqual(
            self.client.patch(
                f"/api/users/{beta_user}", headers=admin, json={"role": "admin"}
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.delete(f"/api/users/{beta_user}", headers=admin).status_code, 404
        )
        taken = self.client.post("/api/users", headers=admin, json={"email": "bob@example.org"})
        self.assertEqual(taken.status_code, 201)
        self.assertNotEqual(taken.json()["id"], beta_user)
        self.assertEqual(
            self.client.post(
                "/api/users", headers=admin, json={"email": "bob@example.org"}
            ).status_code,
            409,
        )

        for body in (
            {"email": "not-an-email"},
            {"email": "x@example.org", "role": "platform_admin"},
        ):
            self.assertEqual(
                self.client.post("/api/users", headers=admin, json=body).status_code, 422
            )

    def test_admins_cannot_lock_themselves_out_or_touch_platform_admins(self) -> None:
        admin_id = self._user("default", "ada@example.org", "admin")
        admin = self._login(admin_id)
        platform_admin = self._user("default", "root@example.org", "platform_admin")

        for body in ({"role": "member"}, {"is_active": False}):
            self.assertEqual(
                self.client.patch(f"/api/users/{admin_id}", headers=admin, json=body).status_code,
                409,
            )
        self.assertEqual(
            self.client.delete(f"/api/users/{admin_id}", headers=admin).status_code, 409
        )
        renamed = self.client.patch(
            f"/api/users/{admin_id}", headers=admin, json={"display_name": "Ada"}
        )
        self.assertEqual(renamed.status_code, 200)

        self.assertEqual(
            self.client.patch(
                f"/api/users/{platform_admin}", headers=admin, json={"is_active": False}
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.delete(f"/api/users/{platform_admin}", headers=admin).status_code, 404
        )

    def test_deactivating_or_deleting_a_user_ends_their_sessions(self) -> None:
        admin = self._login(self._user("alpha", "ada@example.org", "admin"))
        mia_id = self._user("alpha", "mia@example.org")
        mia = self._login(mia_id)

        self.client.patch(f"/api/users/{mia_id}", headers=admin, json={"is_active": False})
        self.assertEqual(self.client.get("/api/me", headers=mia).status_code, 401)

        deleted = self.client.delete(f"/api/users/{mia_id}", headers=admin)
        self.assertEqual(deleted.status_code, 204)
        with self.sessions() as session:
            remaining = session.scalars(select(UserSession.user_id)).all()
        self.assertNotIn(mia_id, remaining)

    def test_users_keep_their_tenant_from_being_deleted(self) -> None:
        self._user("beta", "bob@example.org")
        with self.sessions() as session, self.assertRaises(TenantNotEmptyError):
            delete_tenant(session, "beta")

    def test_the_database_hides_other_tenants_users(self) -> None:
        self._user("alpha", "ada@example.org")
        self._user("beta", "bob@example.org")
        with tenant_scope("alpha"), self.sessions() as session:
            emails = session.scalars(text("SELECT email FROM users")).all()
        self.assertEqual(emails, ["ada@example.org"])

    # -- API keys created by users ---------------------------------------------------

    def test_admins_see_and_revoke_every_key_of_their_tenant_only(self) -> None:
        def create(tenant_id, user_id, name, owner=None):
            with self.sessions() as session:
                return create_api_key(
                    session,
                    user_id=user_id,
                    name=name,
                    scopes=["things:read"],
                    tenant_id=tenant_id,
                    owner_user_id=owner,
                )

        ada_id = self._user("alpha", "ada@example.org", "admin")
        bob_id = self._user("alpha", "bob@example.org", "admin")
        bobs, bobs_token = create("alpha", bob_id, "bob's", owner=bob_id)
        # As the upgrade leaves integration keys: owned by no account.
        old, old_token = create("alpha", "init-admin", "mcp")
        other, other_token = create("beta", "init-admin", "mcp")

        ada = self._login(ada_id)
        listed = self.client.get("/api/keys", headers=ada).json()["items"]
        self.assertEqual(
            {item["id"]: item["owner_email"] for item in listed},
            {bobs.id: "bob@example.org", old.id: None},
        )
        for key, token in ((bobs, bobs_token), (old, old_token)):
            headers = {"Authorization": f"Bearer {token}"}
            self.assertEqual(self.client.get("/api/things", headers=headers).status_code, 200)
            revoked = self.client.delete(f"/api/keys/{key.id}", headers=ada)
            self.assertEqual(revoked.status_code, 200, revoked.text)
            self.assertEqual(self.client.get("/api/things", headers=headers).status_code, 401)
        self.assertEqual(self.client.delete(f"/api/keys/{other.id}", headers=ada).status_code, 404)
        headers = {"Authorization": f"Bearer {other_token}"}
        self.assertEqual(self.client.get("/api/things", headers=headers).status_code, 200)

        carol = self._login(self._user("alpha", "carol@example.org", "member"))
        self.assertEqual(self.client.get("/api/keys", headers=carol).status_code, 403)

    def test_keys_a_user_creates_follow_the_user(self) -> None:
        ada_id = self._user("alpha", "ada@example.org", "admin")
        ada = self._login(ada_id)
        created = self.client.post(
            "/api/keys",
            headers=ada,
            json={"name": "script", "scopes": ["things:read", "keys:manage"]},
        )
        self.assertEqual(created.status_code, 201, created.text)
        key = {"Authorization": f"Bearer {created.json()['raw_key']}"}
        self.assertEqual(created.json()["key"]["tenant_id"], "alpha")
        self.assertEqual(self.client.get("/api/keys", headers=key).status_code, 200)

        # A demoted owner's key loses what the new role lacks.
        with all_tenants_scope(), self.sessions() as session:
            session.execute(update(UserAccount).values(role="member"))
            session.commit()
        self.assertEqual(self.client.get("/api/keys", headers=key).status_code, 403)
        self.assertEqual(self._thing_ids(key), ["urn:test:alpha-lamp"])

        # A deactivated owner's key stops working; a deleted owner's key is gone.
        with all_tenants_scope(), self.sessions() as session:
            session.execute(update(UserAccount).values(is_active=False))
            session.commit()
        self.assertEqual(self.client.get("/api/things", headers=key).status_code, 401)
        with all_tenants_scope(), self.sessions() as session:
            session.delete(session.get(UserAccount, ada_id))
            session.commit()
            self.assertEqual(session.scalars(select(ApiKey)).all(), [])
