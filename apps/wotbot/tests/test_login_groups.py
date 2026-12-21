"""What a tenant takes over from its login: who may join, and who is in which group."""

from __future__ import annotations

import os
from typing import Any

import httpx
from sqlalchemy import select, update

from tests.test_login import (
    SignInCase,
    pytestmark,  # noqa: F401  (skips without a test database)
)
from wotbot.auth.actor import OPERATOR, actor_scope
from wotbot.core.config import get_settings
from wotbot.tenants import all_tenants_scope, tenant_scope
from wotbot.tenants.store import create_tenant, update_tenant
from wotbot.users.groups import GroupMember, add_member, create_group
from wotbot.users.models import UserAccount


class LoginGroupsCase(SignInCase):
    def setUp(self) -> None:
        super().setUp()
        from wotbot.users.group_router import router as groups_router

        self.client.app.include_router(groups_router)

    def _arrive(self, who: str, *groups: str, **claims: Any) -> httpx.Response:
        """Sign in as the provider's user ``who``, who is in these login groups."""
        return self._sign_in(
            **{
                "sub": who,
                "email": f"{who}@example.org",
                "email_verified": True,
                "groups": list(groups),
                **claims,
            }
        )

    def _rule(self, rule: dict[str, str] | None, tenant_id: str = "alpha") -> None:
        with self.sessions() as session:
            update_tenant(session, tenant_id, join_rule=rule, assign_join_rule=True)
            session.commit()

    def _group(self, name: str, login_group: str | None = None, tenant_id: str = "alpha") -> str:
        with tenant_scope(tenant_id), actor_scope(OPERATOR), self.sessions() as session:
            group_id = create_group(session, name=name, login_group=login_group).id
            session.commit()
        return group_id

    def _in_groups(self, user_id: str) -> set[str]:
        with all_tenants_scope(), self.sessions() as session:
            return set(
                session.scalars(select(GroupMember.group_id).where(GroupMember.user_id == user_id))
            )

    def _admin(self) -> dict[str, str]:
        self._invite("alpha", "ada@example.org", "admin")
        token = self._arrive("ada").json()["session_token"]
        return {"Authorization": f"Bearer {token}"}

    def _platform_admin(self) -> dict[str, str]:
        tenant, self.destination = self.destination, {"context": "platform"}
        token = self._arrive("root").json()["session_token"]
        self.destination = tenant
        return {"Authorization": f"Bearer {token}"}


class JoiningTestCase(LoginGroupsCase):
    def test_people_who_match_the_rule_get_an_account(self) -> None:
        self._rule({"group": "/region"})
        me = self._me(self._arrive("vroni", "/region", "/lakeside", name="Vroni"))
        self.assertEqual(
            (me["tenant_id"], me["role"], me["email"], me["preferred_username"]),
            ("alpha", "member", "vroni@example.org", "Vroni"),
        )
        again = self._me(self._arrive("vroni", "/region", email="new@example.org"))
        self.assertEqual(again["user_id"], me["user_id"])  # bound to the identity, not the address

        ada = self._admin()
        listed = {u["email"]: u for u in self.client.get("/api/users", headers=ada).json()["items"]}
        self.assertTrue(listed["vroni@example.org"]["joined_automatically"])
        self.assertFalse(listed["ada@example.org"]["joined_automatically"])

    def test_nobody_else_gets_an_account(self) -> None:
        self.assertEqual(self._arrive("eve", "/region").status_code, 403)  # invite only
        self._rule({"group": "/region"})
        for case, response in {
            "no groups": self._arrive("eve"),
            "another group": self._arrive("eve", "/other", "region", "/region2"),
            "no groups claim": self._arrive("eve", groups=None),
            "an unverified address": self._arrive("eve", "/region", email_verified=False),
            "no address": self._arrive("eve", "/region", email=None),
            "the platform admin's address": self._arrive("root", "/region"),
        }.items():
            with self.subTest(case):
                self.assertEqual(response.status_code, 403, response.text)
        with all_tenants_scope(), self.sessions() as session:
            self.assertEqual(session.scalars(select(UserAccount.email)).all(), [])

    def test_the_rule_can_be_any_claim(self) -> None:
        self._rule({"claim": "tenant_id", "value": "valley"})
        self.assertEqual(self._arrive("eve", tenant_id="other").status_code, 403)
        self.assertEqual(self._arrive("eve").status_code, 403)
        self._me(self._arrive("vroni", tenant_id="valley"))
        self._rule({"claim": "realm_access.roles", "value": "wotbot"})
        self._me(self._arrive("max", realm_access={"roles": ["x", "wotbot"]}))

    def test_a_rule_counts_for_its_own_tenant_only(self) -> None:
        with self.sessions() as session:
            create_tenant(session, tenant_id="beta", title="Beta", oidc_provider="legacy")
            session.commit()
        self._rule({"group": "/region"})
        self.destination = {"context": "tenant", "tenant_id": "beta"}
        self.assertEqual(self._arrive("vroni", "/region").status_code, 403)
        self.destination = {"context": "platform"}
        self.assertEqual(self._arrive("vroni", "/region").status_code, 403)

    def test_an_address_in_use_is_not_taken_over(self) -> None:
        self._rule({"group": "/region"})
        self._invite("alpha", "mia@example.org", "admin")
        mia = self._me(self._arrive("mia", "/region"))
        self.assertEqual(mia["role"], "admin")  # the invitation, not a second account
        taken = self._arrive("eve", "/region", email="mia@example.org")
        self.assertEqual(taken.status_code, 403)

    def test_who_no_longer_matches_is_locked_out(self) -> None:
        self._rule({"group": "/region"})
        group = self._group("Lakeside", "/lakeside")
        first = self._arrive("vroni", "/region", "/lakeside")
        user_id = self._me(first)["user_id"]
        self.assertEqual(self._in_groups(user_id), {group})

        self.assertEqual(self._arrive("vroni", "/lakeside").status_code, 403)
        old = {"Authorization": "Bearer " + first.json()["session_token"]}
        self.assertEqual(self.client.get("/api/me", headers=old).status_code, 401)
        self.assertEqual(self._in_groups(user_id), set())

        back = self._me(self._arrive("vroni", "/region", "/lakeside"))
        self.assertEqual(back["user_id"], user_id)
        self.assertEqual(self._in_groups(user_id), {group})

    def test_invited_people_do_not_have_to_match(self) -> None:
        self._rule({"group": "/region"})
        self._invite("alpha", "guest@example.org")
        self._me(self._arrive("guest"))
        self._me(self._arrive("guest"))

    def test_without_a_rule_those_who_joined_keep_their_account(self) -> None:
        self._rule({"group": "/region"})
        self._me(self._arrive("vroni", "/region"))
        self._rule(None)
        self._me(self._arrive("vroni"))
        self.assertEqual(self._arrive("max", "/region").status_code, 403)

    def test_deactivated_people_do_not_get_a_second_account(self) -> None:
        self._rule({"group": "/region"})
        self._me(self._arrive("vroni", "/region"))
        with all_tenants_scope(), self.sessions() as session:
            session.execute(update(UserAccount).values(is_active=False))
            session.commit()
        self.assertEqual(self._arrive("vroni", "/region").status_code, 403)


class LoginGroupTestCase(LoginGroupsCase):
    def test_membership_follows_the_login(self) -> None:
        self._invite("alpha", "vroni@example.org")
        lakeside, school = self._group("Lakeside", "/lakeside"), self._group("School", "/school")
        by_hand = self._group("By hand")
        user_id = self._me(self._arrive("vroni", "/lakeside", "/unknown"))["user_id"]
        self.assertEqual(self._in_groups(user_id), {lakeside})
        with tenant_scope("alpha"), actor_scope(OPERATOR), self.sessions() as session:
            add_member(session, by_hand, user_id)
            session.commit()

        self._me(self._arrive("vroni", "/school"))
        self.assertEqual(self._in_groups(user_id), {school, by_hand})
        # A provider that stops sending groups grants none.
        self._me(self._arrive("vroni", groups=None))
        self.assertEqual(self._in_groups(user_id), {by_hand})

    def test_a_group_path_includes_the_groups_below_it(self) -> None:
        self._invite("alpha", "vroni@example.org")
        lakeside, admins = (
            self._group("Lakeside", "/lakeside"),
            self._group("Lakeside admins", "/lakeside/lakeside-admins"),
        )
        user_id = self._me(self._arrive("vroni", "/lakeside/lakeside-admins"))["user_id"]
        self.assertEqual(self._in_groups(user_id), {lakeside, admins})
        self._me(self._arrive("vroni", "/lakeside"))
        self.assertEqual(self._in_groups(user_id), {lakeside})
        self._me(self._arrive("vroni", "/lakeside-nord", "/x/lakeside"))
        self.assertEqual(self._in_groups(user_id), set())

    def test_groups_of_another_tenant_are_left_alone(self) -> None:
        with self.sessions() as session:
            create_tenant(session, tenant_id="beta", title="Beta", oidc_provider="legacy")
            session.commit()
        theirs = self._group("Lakeside", "/lakeside", "beta")
        ours = self._group("Lakeside", "/lakeside")
        self._invite("alpha", "vroni@example.org")
        self._invite("beta", "vroni@example.org")
        here = self._me(self._arrive("vroni", "/lakeside"))["user_id"]
        self.destination = {"context": "tenant", "tenant_id": "beta"}
        there = self._me(self._arrive("vroni", "/lakeside"))["user_id"]
        self._me(self._arrive("vroni"))
        self.assertEqual((self._in_groups(here), self._in_groups(there)), ({ours}, set()))
        self.assertNotEqual(ours, theirs)

    def test_the_claim_with_the_groups_is_configurable(self) -> None:
        self._invite("alpha", "vroni@example.org")
        group = self._group("Lakeside", "lakeside")
        os.environ["OIDC_GROUPS_CLAIM"] = "https://example.org/teams"
        self.addCleanup(os.environ.pop, "OIDC_GROUPS_CLAIM", None)
        get_settings.cache_clear()
        claims = {"https://example.org/teams": ["lakeside"], "groups": ["other"]}
        user_id = self._me(self._arrive("vroni", **claims))["user_id"]
        self.assertEqual(self._in_groups(user_id), {group})

    def test_changing_the_provider_empties_linked_groups(self) -> None:
        self._invite("alpha", "vroni@example.org")
        linked, by_hand = self._group("Lakeside", "/lakeside"), self._group("By hand")
        user_id = self._me(self._arrive("vroni", "/lakeside"))["user_id"]
        with tenant_scope("alpha"), actor_scope(OPERATOR), self.sessions() as session:
            add_member(session, by_hand, user_id)
            session.commit()
        self.assertEqual(self._in_groups(user_id), {linked, by_hand})
        with self.sessions() as session:
            update_tenant(session, "alpha", oidc_provider="other")
            session.commit()
        self.assertEqual(self._in_groups(user_id), {by_hand})


class LinkingTestCase(LoginGroupsCase):
    def test_admins_link_groups_to_the_login(self) -> None:
        ada = self._admin()
        mia = self._invite("alpha", "mia@example.org")
        created = self.client.post("/api/groups", headers=ada, json={"name": "Lakeside"}).json()
        self.assertIsNone(created["login_group"])
        url = f"/api/groups/{created['id']}"
        self.client.put(f"{url}/members/{mia}", headers=ada)

        linked = self.client.patch(url, headers=ada, json={"login_group": " /lakeside "})
        self.assertEqual(linked.status_code, 200, linked.text)
        # Its members come from the login alone, so those added by hand are gone.
        self.assertEqual(
            (linked.json()["name"], linked.json()["login_group"], linked.json()["members"]),
            ("Lakeside", "/lakeside", []),
        )
        for method in ("PUT", "DELETE"):
            refused = self.client.request(method, f"{url}/members/{mia}", headers=ada)
            self.assertEqual(refused.status_code, 409, refused.text)

        self._me(self._arrive("mia", "/lakeside"))
        # Renaming it, or naming the same login group again, keeps the members.
        for change in ({"name": "Gemeinde"}, {"login_group": "/lakeside"}):
            kept = self.client.patch(url, headers=ada, json=change).json()
            self.assertEqual((kept["login_group"], kept["members"]), ("/lakeside", [mia]))

        unlinked = self.client.patch(url, headers=ada, json={"login_group": None}).json()
        self.assertEqual((unlinked["login_group"], unlinked["members"]), (None, [mia]))
        self.assertEqual(self.client.delete(f"{url}/members/{mia}", headers=ada).status_code, 204)

    def test_a_login_group_is_linked_once(self) -> None:
        ada = self._admin()
        self._group("Lakeside", "/lakeside")
        for body, expected in (
            ({"name": "Again", "login_group": "/lakeside"}, 409),
            ({"name": "Empty", "login_group": "  "}, 422),
            ({"name": "Long", "login_group": "x" * 513}, 422),
            ({"name": "Any", "login_group": "/"}, 422),
            ({"name": "Other", "login_group": "/other"}, 201),
        ):
            with self.subTest(body["name"]):
                response = self.client.post("/api/groups", headers=ada, json=body)
                self.assertEqual(response.status_code, expected, response.text)
        self.assertIn(
            "/lakeside",
            self.client.post(
                "/api/groups", headers=ada, json={"name": "Again", "login_group": "/lakeside"}
            ).json()["detail"],
        )


class GroupAdminsFromTheLoginTestCase(LoginGroupsCase):
    def _admins(self, group_id: str) -> set[str]:
        with all_tenants_scope(), self.sessions() as session:
            return set(
                session.scalars(
                    select(GroupMember.user_id).where(
                        GroupMember.group_id == group_id, GroupMember.is_admin
                    )
                )
            )

    def test_the_login_names_the_admins_of_a_group(self) -> None:
        ada, mia = self._admin(), self._invite("alpha", "mia@example.org")
        lakeside = self._group("Lakeside", "/lakeside")
        url = f"/api/groups/{lakeside}"
        self._me(self._arrive("mia", "/lakeside"))
        self.client.patch(url, headers=ada, json={"admin_login_group": "/lakeside/admins"})
        self.assertEqual((self._in_groups(mia), self._admins(lakeside)), ({lakeside}, set()))

        self._me(self._arrive("mia", "/lakeside/admins"))
        self.assertEqual(self._admins(lakeside), {mia})
        for method in ("PUT", "DELETE"):
            refused = self.client.request(method, f"{url}/admins/{mia}", headers=ada)
            self.assertEqual(refused.status_code, 409, refused.text)
        self._me(self._arrive("mia", "/lakeside"))
        self.assertEqual((self._in_groups(mia), self._admins(lakeside)), ({lakeside}, set()))
        # An admin group need not lie below the group: its people are members anyway.
        self.client.patch(url, headers=ada, json={"admin_login_group": "lakeside-admins"})
        self._me(self._arrive("mia", "lakeside-admins"))
        self.assertEqual((self._in_groups(mia), self._admins(lakeside)), ({lakeside}, {mia}))
        self._me(self._arrive("mia"))
        self.assertEqual(self._in_groups(mia), set())

    def test_linking_the_admins_resets_them(self) -> None:
        ada, mia = self._admin(), self._invite("alpha", "mia@example.org")
        lakeside = self._group("Lakeside", "/lakeside")
        url = f"/api/groups/{lakeside}"
        self._me(self._arrive("mia", "/lakeside"))
        self.assertEqual(self.client.put(f"{url}/admins/{mia}", headers=ada).status_code, 204)
        linked = self.client.patch(url, headers=ada, json={"admin_login_group": "/admins"})
        self.assertEqual(linked.json()["admins"], [])
        self._me(self._arrive("mia", "/lakeside", "/admins"))
        # Unlinking the group keeps who is in it and who administers it.
        unlinked = self.client.patch(url, headers=ada, json={"login_group": None}).json()
        self.assertEqual(
            (unlinked["admin_login_group"], unlinked["members"], unlinked["admins"]),
            (None, [mia], [mia]),
        )


class RuleAdministrationTestCase(LoginGroupsCase):
    def test_only_the_platform_sets_the_rule(self) -> None:
        root, ada = self._platform_admin(), self._admin()
        url, rule = "/api/tenants/alpha", {"group": "/region"}
        self.assertEqual(
            self.client.patch(url, headers=ada, json={"join_rule": rule}).status_code, 403
        )
        self.assertEqual(
            self.client.patch("/api/tenant", headers=ada, json={"join_rule": rule}).status_code, 422
        )
        saved = self.client.patch(url, headers=root, json={"join_rule": rule})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["join_rule"], rule)
        # Other changes leave it alone.
        kept = self.client.patch(url, headers=root, json={"title": "Alpha 2"}).json()
        self.assertEqual(kept["join_rule"], rule)
        self.assertNotIn("join_rule", self.client.get("/api/tenant", headers=ada).json())

        cleared = self.client.patch(url, headers=root, json={"join_rule": None}).json()
        self.assertIsNone(cleared["join_rule"])
        logged = self.client.get(
            "/api/platform/audit-logs?action=tenant.join_rule", headers=root
        ).json()["items"]
        self.assertEqual(len(logged), 2)

    def test_rules_anyone_could_meet_are_refused(self) -> None:
        root = self._platform_admin()
        for rule in (
            {},
            {"group": " "},
            {"group": "/"},
            {"claim": "tenant_id"},
            {"claim": "tenant_id", "value": ""},
            {"group": "/region", "claim": "tenant_id", "value": "valley"},
            # People can change these themselves at most providers.
            {"claim": "name", "value": "Vroni"},
            {"claim": "preferred_username", "value": "vroni"},
            {"claim": "email_verified", "value": "true"},
        ):
            with self.subTest(rule):
                response = self.client.patch(
                    "/api/tenants/alpha", headers=root, json={"join_rule": rule}
                )
                self.assertEqual(response.status_code, 422, response.text)

    def test_a_test_sign_in_shows_what_arrives(self) -> None:
        root = self._platform_admin()
        url = "/api/platform/auth-providers/legacy/test?interactive=true"
        started = self.client.post(url, headers=root).json()
        code, state = self.provider.authorize(
            started["authorization_url"],
            sub="vroni",
            email="vroni@example.org",
            email_verified=False,
            groups=["/region", "/lakeside"],
            tenant_id="valley",
        )
        result = self.client.post("/api/auth/callback", json={"code": code, "state": state}).json()
        self.assertNotIn("session_token", result)
        self.assertEqual(
            result["received"],
            {
                "email": "vroni@example.org",
                "email_verified": False,
                "groups_claim": "groups",
                "groups": ["/lakeside", "/region"],
                "checked_in_sessions": False,
                "other_claims": {"tenant_id": ["valley"]},
            },
        )
        with all_tenants_scope(), self.sessions() as session:
            emails = session.scalars(select(UserAccount.email)).all()
        self.assertEqual(emails, ["root@example.org"])

    def test_testing_the_connection_names_missing_scopes(self) -> None:
        root, url = self._platform_admin(), "/api/platform/auth-providers/legacy/test"
        # The provider need not list its scopes.
        self.assertEqual(
            self.client.post(url, headers=root).json(), {"ok": True, "missing_scopes": []}
        )
        self.provider.metadata = {"scopes_supported": ["openid", "profile", "offline_access"]}
        self.assertEqual(
            self.client.post(url, headers=root).json(), {"ok": True, "missing_scopes": ["email"]}
        )
