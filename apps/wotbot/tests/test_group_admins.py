"""Group admins manage the Things of their group, and nothing else."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

from sqlalchemy import text, update
from sqlalchemy.exc import DBAPIError

from tests.test_thing_sharing import (
    _OK,
    LAMP,
    SAFE,
    SharedThings,
    _td,
    pytestmark,  # noqa: F401  (skips without a test database)
)
from wotbot.agent.tool_access import GROUP_ADMIN_TOOLS, TOOL_SCOPES, rights_note, tool_allowed
from wotbot.agent.tools.wot_registry import things_delete, things_upsert
from wotbot.api.wot_runtime import WotRuntimeClient
from wotbot.api_keys.router import router as keys_router
from wotbot.api_keys.store import create_api_key
from wotbot.auth.actor import OPERATOR, Actor, actor_for, actor_scope
from wotbot.auth.providers import get_account_principal, get_agent_principal
from wotbot.auth.router import router as me_router
from wotbot.catalog.models import Thing
from wotbot.catalog.sharing import Share, replace_shares, require_usable_thing
from wotbot.catalog.store import create_thing
from wotbot.core.scopes import GROUP_ADMIN_SCOPE, ROLE_SCOPES, VALID_SCOPES
from wotbot.discovery.routes import router as discovery_router
from wotbot.panels.router import router as panels_router
from wotbot.tenants import all_tenants_scope, tenant_scope
from wotbot.tenants.router import router as tenants_router
from wotbot.tenants.visibility import visible_thing_ids
from wotbot.users.group_router import router as groups_router
from wotbot.users.groups import add_member, create_group, remove_member, set_group_admin
from wotbot.users.models import UserAccount
from wotbot.users.router import router as users_router
from wotbot.users.store import create_user
from wotbot.virtual_things.schemas import DefineVirtualThingRequest
from wotbot.virtual_things.store import VirtualThingStore

PUMP, WEIR = "urn:alpha:pump", "urn:alpha:weir"
BASIC = {"scheme": "basic", "credentials": {"username": "u", "password": "p"}}


class GroupAdminCase(SharedThings):
    """As in ``SharedThings``; besides, Lea is the admin of Lakeside, where Max is a
    member, and Rita of Riverside. The pump belongs to Lakeside and is shared with
    nobody. The weir belongs to Riverside and is shared with Lakeside to view."""

    def setUp(self) -> None:
        super().setUp()
        for router in (
            me_router,
            groups_router,
            users_router,
            discovery_router,
            panels_router,
            tenants_router,
            keys_router,
        ):
            self.client.app.include_router(router)
        with tenant_scope("alpha"), actor_scope(OPERATOR), self.sessions() as session:
            for name in ("lea", "rita"):
                email = f"{name}@example.org"
                self.ids[name] = create_user(session, email=email, role="member").id
            self.lakeside = create_group(session, name="Lakeside").id
            self.riverside = create_group(session, name="Riverside").id
            for group_id, admin in ((self.lakeside, "lea"), (self.riverside, "rita")):
                add_member(session, group_id, self.ids[admin])
                set_group_admin(session, group_id, self.ids[admin], True)
            add_member(session, self.lakeside, self.ids["max"])
            create_thing(session, _td(PUMP), group_id=self.lakeside)
            create_thing(session, _td(WEIR), group_id=self.riverside)
            replace_shares(session, WEIR, [Share(None, "view", self.lakeside)], created_by=None)
            session.commit()
        self.lea, self.rita = self._actor("lea"), self._actor("rita")
        self.as_lea, self.as_rita = self._signed_in(self.lea), self._signed_in(self.rita)
        self.as_ada, self.as_max = self._signed_in(self.ada), self._signed_in(self.max)

    def _actor(self, name: str) -> Actor:
        """Whom the sign-in, and with it the agent, of this person acts for now."""
        principal = get_account_principal(self.ids[name], session_factory=self.sessions)
        assert principal is not None
        return actor_for(principal)

    def _sql(self, actor: Actor, statement: str) -> int:
        """What a hole in the application could do: any SQL, with the actor's rights."""
        with tenant_scope("alpha"), actor_scope(actor), self.sessions() as session:
            changed = session.execute(text(statement)).rowcount
            session.commit()
        return changed

    def _rows(self, query: str) -> list[tuple]:
        with all_tenants_scope(), self.sessions() as session:
            return [tuple(row) for row in session.execute(text(query))]

    def _group_of(self, thing_id: str) -> str | None:
        return self._rows(f"SELECT group_id FROM things WHERE id = '{thing_id}'")[0][0]

    def _things(self, headers: dict[str, str]) -> dict[str, dict]:
        response = self.client.get("/api/things", headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        return {item["id"]: item for item in response.json()["items"]}

    def _share(self, headers: dict[str, str], thing_id: str, *shares: dict, **more) -> int:
        self.response = self.client.put(
            f"/api/thing-shares/{thing_id}", headers=headers, json={"shares": shares, **more}
        )
        return self.response.status_code

    def _second_group(self) -> str:
        """Lea administers the harbour as well."""
        with tenant_scope("alpha"), actor_scope(OPERATOR), self.sessions() as session:
            group_id = create_group(session, name="Harbour").id
            add_member(session, group_id, self.ids["lea"])
            set_group_admin(session, group_id, self.ids["lea"], True)
            session.commit()
        return group_id


class SeeingTestCase(GroupAdminCase):
    def test_admins_of_a_group_see_its_things_without_a_share(self) -> None:
        self.assertEqual(self._seen_by(self.lea), [LAMP, PUMP, WEIR])
        self.assertEqual(self._seen_by(self.rita), [LAMP, WEIR])
        with tenant_scope("alpha"), actor_scope(self.lea):
            self.assertEqual(visible_thing_ids(), [LAMP, PUMP, WEIR])
        # Its other members do not: that takes a share.
        self.assertEqual(self._seen_by(self.max), [LAMP, WEIR])

    def test_listings_say_which_things_one_manages(self) -> None:
        seen = self._things(self.as_lea)
        self.assertEqual(
            {thing: item["access"] for thing, item in seen.items()},
            {PUMP: "manage", WEIR: "view", LAMP: "view"},
        )
        self.assertEqual(seen[PUMP]["group"], {"id": self.lakeside, "name": "Lakeside"})
        self.assertEqual(seen[PUMP]["sharing"], {"everyone": None, "groups": 0, "people": 0})
        for other in (WEIR, LAMP):
            self.assertFalse({"group", "sharing"} & seen[other].keys())
        self.assertEqual(self._things(self.as_ada)[WEIR]["group"]["name"], "Riverside")
        self.assertIsNone(self._things(self.as_ada)[SAFE]["group"])

    def test_they_operate_their_things(self) -> None:
        with tenant_scope("alpha"), actor_scope(self.lea):
            require_usable_thing(PUMP)
        body = {"action_name": "toggle"}
        with patch.object(WotRuntimeClient, "_request", AsyncMock(return_value=_OK)):
            statuses = [
                self.client.post(
                    "/api/wot/runtime/invoke-action",
                    headers=headers,
                    json={"thing_id": thing_id, **body},
                ).status_code
                for headers, thing_id in (
                    (self.as_lea, PUMP),
                    # The code they run in the sandbox.
                    (self._token(self.lea), PUMP),
                    (self.as_lea, WEIR),
                    (self._token(self.lea), WEIR),
                    (self.as_max, PUMP),
                )
            ]
        self.assertEqual(statuses, [200, 200, 403, 403, 404])

    def test_the_session_names_their_groups(self) -> None:
        me = self.client.get("/api/me", headers=self.as_lea).json()
        self.assertEqual(me["administers"], [{"id": self.lakeside, "name": "Lakeside"}])
        self.assertEqual(me["scopes"], [*ROLE_SCOPES["member"], GROUP_ADMIN_SCOPE])
        for headers in (self.as_max, self.as_ada):
            me = self.client.get("/api/me", headers=headers).json()
            self.assertEqual(me["administers"], [])
            self.assertNotIn(GROUP_ADMIN_SCOPE, me["scopes"])


class ChangingTestCase(GroupAdminCase):
    def _change(self, headers: dict[str, str], thing_id: str) -> int:
        document = {**_td(thing_id), "title": "changed"}
        url = f"/api/things/{thing_id}"
        return self.client.put(url, headers=headers, json=document).status_code

    def test_they_change_and_delete_only_the_things_of_their_group(self) -> None:
        self.assertEqual(self._change(self.as_lea, PUMP), 200)
        self.assertEqual(self._change(self.as_lea, WEIR), 403)
        self.assertEqual(self._change(self.as_lea, LAMP), 403)
        self.assertEqual(self._change(self.as_max, PUMP), 403)
        delete = self.client.delete
        self.assertEqual(delete(f"/api/things/{WEIR}", headers=self.as_lea).status_code, 403)
        self.assertEqual(delete(f"/api/things/{SAFE}", headers=self.as_lea).status_code, 404)
        self.assertEqual(delete(f"/api/things/{PUMP}", headers=self.as_rita).status_code, 404)
        self.assertEqual(
            self._rows("SELECT id FROM things WHERE title = 'changed'"),
            [(PUMP,)],
        )
        self.assertEqual(delete(f"/api/things/{PUMP}", headers=self.as_lea).status_code, 200)
        self.assertNotIn(PUMP, self._things(self.as_ada))

    def test_new_things_belong_to_their_group_which_may_view_them(self) -> None:
        created = self.client.post("/api/things", headers=self.as_lea, json=_td("urn:alpha:new"))
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(self._group_of("urn:alpha:new"), self.lakeside)
        self.assertEqual(self._things(self.as_max)["urn:alpha:new"]["access"], "view")
        self.assertNotIn("urn:alpha:new", self._things(self.as_rita))
        # Writing to an ID that does not exist yet adds it as well.
        put = self.client.put(
            "/api/things/urn:alpha:put", headers=self.as_lea, json=_td("urn:alpha:put")
        )
        self.assertEqual(put.status_code, 200, put.text)
        self.assertEqual(self._group_of("urn:alpha:put"), self.lakeside)
        other = self.client.put(
            "/api/things/urn:alpha:a", headers=self.as_lea, json=_td("urn:alpha:b")
        )
        self.assertEqual(other.status_code, 400, other.text)

    def test_they_cannot_add_things_elsewhere(self) -> None:
        for headers, group_id, status in (
            (self.as_lea, self.riverside, 403),
            (self.as_lea, "unknown", 403),
            (self.as_max, None, 403),
            (self.as_max, self.lakeside, 403),
            (self.as_ada, "unknown", 422),
        ):
            params = {} if group_id is None else {"group_id": group_id}
            with self.subTest(group_id=group_id):
                response = self.client.post(
                    "/api/things", headers=headers, json=_td("urn:alpha:new"), params=params
                )
                self.assertEqual(response.status_code, status, response.text)
                response = self.client.put(
                    "/api/things/urn:alpha:new",
                    headers=headers,
                    json=_td("urn:alpha:new"),
                    params=params,
                )
                self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(self._rows("SELECT 1 FROM things WHERE id = 'urn:alpha:new'"), [])

    def test_admins_of_several_groups_say_which(self) -> None:
        harbour = self._second_group()
        post = self.client.post
        unclear = post("/api/things", headers=self.as_lea, json=_td("urn:alpha:new"))
        self.assertEqual(unclear.status_code, 422)
        self.assertIn(f"Harbour ({harbour}), Lakeside ({self.lakeside})", unclear.text)
        created = post(f"/api/things?group_id={harbour}", headers=self.as_lea, json=_td("urn:a:b"))
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(self._group_of("urn:a:b"), harbour)

    def test_an_id_in_use_is_not_taken_over(self) -> None:
        """The safe exists, though Lea does not see it."""
        before = self._rows("SELECT * FROM things ORDER BY id")
        created = self.client.post("/api/things", headers=self.as_lea, json=_td(SAFE))
        self.assertEqual(created.status_code, 409, created.text)
        self.assertEqual(self._change(self.as_lea, SAFE), 409)
        self.assertEqual(self._rows("SELECT * FROM things ORDER BY id"), before)

    def test_virtual_things_stay_with_the_tenants_admins(self) -> None:
        virtual = "urn:alpha:virtual"
        with tenant_scope("alpha"), actor_scope(OPERATOR):
            store = VirtualThingStore(self.sessions)
            request = DefineVirtualThingRequest(id=virtual, title="V", td=_td(virtual), bindings=[])
            store.define_thing(request)
            # One that takes the place of a Thing of the group.
            store.define_thing(request.model_copy(update={"id": PUMP, "td": _td(PUMP)}))
        self.assertIsNone(self._group_of(PUMP))
        self.assertNotIn(PUMP, self._things(self.as_lea))
        created = self.client.post("/api/things", headers=self.as_lea, json=_td(virtual))
        self.assertEqual(created.status_code, 409, created.text)
        self.assertEqual(self._share(self.as_ada, PUMP, group_id=self.lakeside), 409)
        self.assertIsNone(self._group_of(PUMP))

    def test_they_cannot_take_over_things_even_with_raw_sql(self) -> None:
        mine, pump = f"group_id = '{self.lakeside}'", f"WHERE id = '{PUMP}'"
        before = self._rows("SELECT * FROM things ORDER BY id")
        for harmless in (
            # They see the weir and the lamp, and not the safe.
            f"UPDATE things SET {mine}",
            f"UPDATE things SET {mine} WHERE id <> '{PUMP}'",
            f"UPDATE things SET title = 'mine' WHERE id <> '{PUMP}'",
            f"DELETE FROM things WHERE id <> '{PUMP}'",
        ):
            with self.subTest(harmless):
                self._sql(self.lea, harmless)
                self.assertEqual(self._rows("SELECT * FROM things ORDER BY id"), before)
        new = (
            "INSERT INTO things (tenant_id, id, title, description, tags, document, document_hash, "
        )
        row = "('{0}', '{1}', 't', '', '[]', '{{}}', 'h', {2})"
        for refused in (
            # Give it away, or to nobody.
            f"UPDATE things SET group_id = '{self.riverside}' {pump}",
            f"UPDATE things SET group_id = NULL {pump}",
            f"UPDATE things SET tenant_id = 'beta' {pump}",
            f"{new} group_id) VALUES " + row.format("alpha", "urn:x", f"'{self.riverside}'"),
            f"{new} group_id) VALUES " + row.format("alpha", "urn:x", "NULL"),
            f"{new} group_id) VALUES " + row.format("beta", "urn:x", f"'{self.lakeside}'"),
            f"{new} group_id) VALUES "
            + row.format("alpha", SAFE, f"'{self.lakeside}'")
            + f" ON CONFLICT (tenant_id, id) DO UPDATE SET {mine}",
            f"{new} group_id) VALUES "
            + row.format("alpha", WEIR, f"'{self.lakeside}'")
            + f" ON CONFLICT (tenant_id, id) DO UPDATE SET {mine}",
        ):
            with self.subTest(refused), self.assertRaisesRegex(DBAPIError, "row-level security"):
                self._sql(self.lea, refused)
            self.assertEqual(self._rows("SELECT * FROM things ORDER BY id"), before)


class CredentialsTestCase(GroupAdminCase):
    def _store(self, headers: dict[str, str], thing_id: str) -> int:
        url = f"/api/credentials/{thing_id}/basic_sc"
        return self.client.put(url, headers=headers, json=BASIC).status_code

    def _listed(self, headers: dict[str, str], thing_id: str) -> tuple[int, int]:
        response = self.client.get(f"/api/credentials/{thing_id}", headers=headers)
        return response.status_code, len(response.json().get("items", []))

    def test_they_manage_the_credentials_of_their_things_only(self) -> None:
        self.assertEqual(self._store(self.as_ada, WEIR), 200)
        self.assertEqual(self._store(self.as_ada, SAFE), 200)
        self.assertEqual(self._store(self.as_lea, PUMP), 200)
        self.assertEqual(self._store(self.as_lea, WEIR), 403)
        self.assertEqual(self._store(self.as_lea, SAFE), 404)
        self.assertEqual(self._store(self.as_max, PUMP), 403)
        self.assertEqual(self._listed(self.as_lea, PUMP), (200, 1))
        self.assertEqual(self._listed(self.as_lea, WEIR), (403, 0))
        self.assertEqual(self._listed(self.as_lea, SAFE), (404, 0))
        self.assertEqual(self._listed(self.as_max, PUMP), (403, 0))
        shown = self.client.get(f"/api/credentials/{PUMP}", headers=self.as_lea)
        self.assertNotIn("password", shown.text)
        for thing_id, status in ((WEIR, 403), (SAFE, 404), (PUMP, 200)):
            url = f"/api/credentials/{thing_id}/basic_sc"
            response = self.client.delete(url, headers=self.as_lea)
            self.assertEqual(response.status_code, status, response.text)
        left = self._rows("SELECT thing_id FROM thing_credentials ORDER BY 1")
        self.assertEqual(left, [(SAFE,), (WEIR,)])

    def test_no_credentials_of_others_even_with_raw_sql(self) -> None:
        for thing_id in (PUMP, WEIR, SAFE):
            self.assertEqual(self._store(self.as_ada, thing_id), 200)
        with tenant_scope("alpha"), actor_scope(self.lea), self.sessions() as session:
            seen = session.execute(text("SELECT thing_id FROM thing_credentials")).scalars().all()
        self.assertEqual(seen, [PUMP])
        self.assertEqual(self._sql(self.lea, "UPDATE thing_credentials SET scheme = 'x'"), 1)
        for statement in (
            f"UPDATE thing_credentials SET thing_id = '{WEIR}', security_name = 'x'",
            (
                "INSERT INTO thing_credentials (id, tenant_id, thing_id, security_name, scheme, "
                f"credentials) VALUES ('c', 'alpha', '{WEIR}', 'x', 'basic', '{{}}')"
            ),
        ):
            with self.subTest(statement):
                with self.assertRaisesRegex(DBAPIError, "row-level security"):
                    self._sql(self.lea, statement)
        self.assertEqual(self._sql(self.lea, "DELETE FROM thing_credentials"), 1)

    def test_credentials_go_with_the_thing(self) -> None:
        self.assertEqual(self._store(self.as_ada, PUMP), 200)
        deleted = self.client.delete(f"/api/things/{PUMP}", headers=self.as_lea)
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(self._rows("SELECT * FROM thing_credentials"), [])
        # So nobody gets them by adding a Thing with the same ID.
        created = self.client.post("/api/things", headers=self.as_rita, json=_td(PUMP))
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(self._listed(self.as_rita, PUMP), (200, 0))


class SharingTestCase(GroupAdminCase):
    def test_they_share_with_their_group_and_its_people(self) -> None:
        group = {"group_id": self.lakeside, "level": "use"}
        person = {"user_id": self.ids["max"], "level": "view"}
        self.assertEqual(self._share(self.as_lea, PUMP, group, person), 200, self.response.text)
        self.assertEqual(
            [(share["name"], share["level"]) for share in self.response.json()["shares"]],
            [("Lakeside", "use"), ("max@example.org", "view")],
        )
        self.assertEqual(self._things(self.as_max)[PUMP]["access"], "use")

    def test_they_share_with_nobody_else(self) -> None:
        before = self._rows("SELECT thing_id, user_id, group_id, level FROM thing_shares")
        for share in (
            {"level": "view"},
            {"user_id": self.ids["mia"], "level": "view"},
            {"user_id": self.ids["rita"], "level": "view"},
        ):
            with self.subTest(share):
                self.assertEqual(self._share(self.as_lea, PUMP, share), 403, self.response.text)
        # Groups they cannot look up are as good as unknown.
        share = {"group_id": self.riverside, "level": "view"}
        self.assertEqual(self._share(self.as_lea, PUMP, share), 422)
        for thing_id, status in ((WEIR, 403), (LAMP, 403), (SAFE, 404)):
            share = {"group_id": self.lakeside, "level": "use"}
            self.assertEqual(self._share(self.as_lea, thing_id, share), status)
            url = f"/api/thing-shares/{thing_id}"
            self.assertEqual(self.client.get(url, headers=self.as_lea).status_code, status)
        self.assertEqual(self._share(self.as_max, PUMP), 403)
        after = self._rows("SELECT thing_id, user_id, group_id, level FROM thing_shares")
        self.assertEqual(after, before)

    def test_shares_of_the_tenants_admins_can_be_kept_or_stopped(self) -> None:
        everyone = {"level": "view"}
        theirs = {"group_id": self.riverside, "level": "view"}
        mia = {"user_id": self.ids["mia"], "level": "use"}
        own = {"group_id": self.lakeside, "level": "view"}
        self.assertEqual(self._share(self.as_ada, PUMP, everyone, theirs, mia), 200)
        made = self._rows(f"SELECT id, created_by FROM thing_shares WHERE thing_id = '{PUMP}'")
        self.assertEqual(self._share(self.as_lea, PUMP, everyone, theirs, mia, own), 200)
        kept = self._rows(f"SELECT id, created_by FROM thing_shares WHERE thing_id = '{PUMP}'")
        self.assertLess(set(made), set(kept))
        names = {share["name"] for share in self.response.json()["shares"]}
        self.assertEqual(names, {None, "mia@example.org", "Lakeside"})  # not Riverside's
        for raised in (everyone, theirs):
            shares = [s | {"level": "use"} if s is raised else s for s in (everyone, theirs, mia)]
            self.assertEqual(self._share(self.as_lea, PUMP, *shares), 403, self.response.text)
        self.assertEqual(self._share(self.as_lea, PUMP, own), 200)
        self.assertNotIn(PUMP, self._things(self._signed_in(self.mia)))

    def test_they_learn_only_about_their_own_people(self) -> None:
        offered = self.client.get(f"/api/thing-shares/{PUMP}", headers=self.as_lea).json()
        self.assertEqual(
            offered["may_share_with"],
            {
                "everyone": False,
                "groups": [{"id": self.lakeside, "name": "Lakeside", "members": 2}],
                "people": [
                    {"id": self.ids["lea"], "name": "lea@example.org"},
                    {"id": self.ids["max"], "name": "max@example.org"},
                ],
            },
        )
        for url in ("/api/groups", "/api/users"):
            self.assertEqual(self.client.get(url, headers=self.as_lea).status_code, 403)
        offered = self.client.get(f"/api/thing-shares/{PUMP}", headers=self.as_ada).json()
        self.assertTrue(offered["may_share_with"]["everyone"])
        self.assertEqual(len(offered["may_share_with"]["groups"]), 2)
        self.assertEqual(len(offered["may_share_with"]["people"]), 4)  # all but the admin

    def test_no_sharing_beyond_their_group_even_with_raw_sql(self) -> None:
        self.assertEqual(
            self._share(self.as_ada, PUMP, {"group_id": self.riverside, "level": "view"}), 200
        )
        before = self._rows("SELECT * FROM thing_shares ORDER BY id")
        insert = "INSERT INTO thing_shares (tenant_id, thing_id, user_id, group_id, level) VALUES "
        refused = (
            f"{insert} ('alpha', '{PUMP}', NULL, NULL, 'view')",
            f"{insert} ('alpha', '{PUMP}', '{self.ids['mia']}', NULL, 'view')",
            f"{insert} ('alpha', '{WEIR}', '{self.ids['lea']}', NULL, 'use')",
            f"{insert} ('alpha', '{SAFE}', NULL, '{self.lakeside}', 'use')",
            f"UPDATE thing_shares SET level = 'use' WHERE thing_id = '{PUMP}'",
            f"UPDATE thing_shares SET group_id = NULL WHERE thing_id = '{PUMP}'",
        )
        for statement in refused:
            with self.subTest(statement):
                with self.assertRaisesRegex(DBAPIError, "row-level security"):
                    self._sql(self.lea, statement)
        for harmless in (
            # The weir is shared with Lakeside, so Lea sees that share.
            f"UPDATE thing_shares SET level = 'use' WHERE thing_id <> '{PUMP}'",
            f"UPDATE thing_shares SET thing_id = '{PUMP}' WHERE thing_id = '{WEIR}'",
            f"DELETE FROM thing_shares WHERE thing_id <> '{PUMP}'",
        ):
            with self.subTest(harmless):
                self.assertEqual(self._sql(self.lea, harmless), 0)
        self.assertEqual(self._rows("SELECT * FROM thing_shares ORDER BY id"), before)
        self.assertEqual(self._sql(self.lea, "DELETE FROM thing_shares"), 1)

    def test_who_may_move_a_thing_to_another_group(self) -> None:
        keep = {"group_id": self.lakeside, "level": "view"}
        for group_id, status in ((self.riverside, 403), (None, 403), ("unknown", 403)):
            self.assertEqual(self._share(self.as_lea, PUMP, keep, group_id=group_id), status)
            self.assertEqual(self._group_of(PUMP), self.lakeside)
        harbour = self._second_group()
        self.assertEqual(self._share(self.as_lea, PUMP, keep, group_id=harbour), 200)
        self.assertEqual(self.response.json()["group"], {"id": harbour, "name": "Harbour"})

        self.assertEqual(self._share(self.as_ada, SAFE, group_id="unknown"), 422)
        self.assertEqual(self._share(self.as_ada, SAFE, group_id=self.riverside), 200)
        self.assertIn(SAFE, self._things(self.as_rita))
        # Leaving it out leaves it as it is.
        self.assertEqual(self._share(self.as_ada, SAFE), 200)
        self.assertEqual(self._group_of(SAFE), self.riverside)
        self.assertEqual(self._share(self.as_ada, SAFE, group_id=None), 200)
        self.assertNotIn(SAFE, self._things(self.as_rita))


class LimitsTestCase(GroupAdminCase):
    def _change_as_operator(self, change) -> None:
        with tenant_scope("alpha"), actor_scope(OPERATOR), self.sessions() as session:
            change(session)
            session.commit()

    def test_the_rights_end_at_once(self) -> None:
        lea = self.ids["lea"]
        demote = lambda session: set_group_admin(session, self.lakeside, lea, False)
        leave = lambda session: remove_member(session, self.lakeside, lea)
        for end in (demote, leave):
            with self.subTest(end):
                self._change_as_operator(end)
                url = f"/api/things/{PUMP}"
                self.assertEqual(
                    self.client.put(url, headers=self.as_lea, json=_td(PUMP)).status_code, 403
                )
                self.assertNotIn(PUMP, self._things(self.as_lea))
                # What is still running for them, with the rights it started with.
                self.assertNotIn(PUMP, self._seen_by(self.lea))
                self.assertEqual(self._sql(self.lea, "UPDATE things SET title = 'x'"), 0)
                self._change_as_operator(lambda session: add_member(session, self.lakeside, lea))
                self._change_as_operator(
                    lambda session: set_group_admin(session, self.lakeside, lea, True)
                )
                self.assertIn(PUMP, self._things(self.as_lea))

    def test_things_outlive_their_group(self) -> None:
        deleted = self.client.delete(f"/api/groups/{self.lakeside}", headers=self.as_ada)
        self.assertEqual(deleted.status_code, 204, deleted.text)
        self.assertIsNone(self._group_of(PUMP))
        self.assertEqual(self._things(self.as_ada)[PUMP]["access"], "manage")
        self.assertNotIn(PUMP, self._things(self.as_lea))

    def test_nothing_else_of_the_tenant_is_theirs(self) -> None:
        lea, group = self.ids["lea"], f"/api/groups/{self.lakeside}"
        calls = (
            ("GET", "/api/virtual-things/definitions", None),
            ("POST", f"/api/virtual-things/{PUMP}/actions/x", {}),
            ("GET", "/api/discovery/sources", None),
            ("GET", "/api/keys", None),
            ("POST", "/api/keys", {"name": "k", "scopes": ["things:read"]}),
            ("GET", "/api/users", None),
            ("POST", "/api/users", {"email": "new@example.org"}),
            ("PATCH", f"/api/users/{lea}", {"role": "admin"}),
            ("GET", "/api/groups", None),
            ("POST", "/api/groups", {"name": "New"}),
            ("PATCH", group, {"name": "Mine"}),
            ("PATCH", group, {"admin_login_group": "/x"}),
            ("DELETE", group, None),
            ("PUT", f"{group}/members/{self.ids['mia']}", None),
            ("PUT", f"{group}/admins/{self.ids['max']}", None),
            ("DELETE", f"{group}/admins/{lea}", None),
            ("PATCH", "/api/tenant", {"title": "Mine"}),
        )
        for method, url, body in calls:
            with self.subTest(f"{method} {url}"):
                response = self.client.request(method, url, headers=self.as_lea, json=body)
                self.assertEqual(response.status_code, 403, response.text)

    def test_they_cannot_change_groups_even_with_raw_sql(self) -> None:
        with tenant_scope("alpha"), actor_scope(self.lea), self.sessions() as session:
            groups = session.execute(text("SELECT name FROM user_groups")).scalars().all()
            members = session.execute(text("SELECT user_id FROM group_members")).scalars().all()
        self.assertEqual(groups, ["Lakeside"])
        self.assertEqual(set(members), {self.ids["lea"], self.ids["max"]})
        for statement in (
            "UPDATE group_members SET is_admin = true",
            f"UPDATE group_members SET group_id = '{self.riverside}'",
            (
                "INSERT INTO group_members (tenant_id, group_id, user_id, is_admin) VALUES "
                f"('alpha', '{self.riverside}', '{self.ids['lea']}', true)"
            ),
            "UPDATE user_groups SET name = 'mine'",
            "INSERT INTO user_groups (id, tenant_id, name) VALUES ('g', 'alpha', 'G')",
        ):
            with self.subTest(statement):
                with self.assertRaisesRegex(DBAPIError, "row-level security"):
                    self._sql(self.lea, statement)
        self.assertEqual(self._sql(self.lea, "DELETE FROM group_members"), 0)
        self.assertEqual(self._sql(self.lea, "DELETE FROM user_groups"), 0)

    def test_being_a_member_of_another_group_is_not_administering_it(self) -> None:
        with tenant_scope("alpha"), actor_scope(OPERATOR), self.sessions() as session:
            add_member(session, self.riverside, self.ids["lea"])
            session.commit()
        for thing_id in (PUMP, WEIR):
            url = f"/api/credentials/{thing_id}/basic_sc"
            self.assertEqual(self.client.put(url, headers=self.as_ada, json=BASIC).status_code, 200)
        lea = self._actor("lea")
        self.assertEqual(self._things(self.as_lea)[WEIR]["access"], "view")
        me = self.client.get("/api/me", headers=self.as_lea).json()
        self.assertEqual(me["administers"], [{"id": self.lakeside, "name": "Lakeside"}])
        offered = self.client.get(f"/api/thing-shares/{PUMP}", headers=self.as_lea).json()
        self.assertEqual([g["name"] for g in offered["may_share_with"]["groups"]], ["Lakeside"])
        self.assertEqual(self._share(self.as_lea, WEIR), 403)
        url = f"/api/credentials/{WEIR}"
        self.assertEqual(self.client.get(url, headers=self.as_lea).status_code, 403)
        with tenant_scope("alpha"), actor_scope(lea), self.sessions() as session:
            credentials = session.execute(text("SELECT thing_id FROM thing_credentials"))
            self.assertEqual(credentials.scalars().all(), [PUMP])
            shares = session.execute(text("SELECT thing_id FROM thing_shares ORDER BY 1"))
            # Those for everyone and for Lakeside, which she may see but not change.
            self.assertEqual(shares.scalars().all(), [LAMP, WEIR])
        self.assertEqual(self._sql(lea, f"DELETE FROM thing_shares WHERE thing_id = '{WEIR}'"), 0)
        self.assertEqual(self._sql(lea, f"UPDATE things SET title = 'x' WHERE id = '{WEIR}'"), 0)

    def test_members_cannot_make_themselves_admins(self) -> None:
        with self.assertRaisesRegex(DBAPIError, "row-level security"):
            self._sql(self.max, "UPDATE group_members SET is_admin = true")
        # Claiming the right without being an admin of any group gives nothing.
        pretender = Actor(scopes=self.lea.scopes, user_id=self.ids["max"])
        self.assertEqual(self._seen_by(pretender), [LAMP, WEIR])
        self.assertEqual(self._sql(pretender, "UPDATE things SET title = 'x'"), 0)

    def test_api_keys_never_have_the_right(self) -> None:
        self.assertNotIn(GROUP_ADMIN_SCOPE, VALID_SCOPES)
        scopes = ["agent:invoke", "things:read", "things:write", "things:delete"]
        with tenant_scope("alpha"), self.sessions() as session:
            record, key = create_api_key(
                session, "lea", "k", scopes, tenant_id="alpha", owner_user_id=self.ids["lea"]
            )
            session.execute(
                text("UPDATE api_keys SET scopes = scopes || :scope"),
                {"scope": f'["{GROUP_ADMIN_SCOPE}"]'},
            )
            session.commit()
        principal = get_agent_principal(record.id, session_factory=self.sessions)
        self.assertEqual(principal.scopes, ["agent:invoke", "things:read"])
        headers = {"Authorization": f"Bearer {key}"}
        self.assertNotIn(PUMP, self._things(headers))
        refused = self.client.put(f"/api/things/{PUMP}", headers=headers, json=_td(PUMP))
        self.assertEqual(refused.status_code, 403)

    def test_a_tenants_groups_count_there_only(self) -> None:
        with tenant_scope("beta"), actor_scope(OPERATOR), self.sessions() as session:
            group_id = create_group(session, name="Lakeside").id
            create_thing(session, _td(PUMP), group_id=group_id)
            session.commit()
        self.assertEqual(self._share(self.as_ada, SAFE, group_id=group_id), 422)
        url = f"/api/things?group_id={group_id}"
        self.assertEqual(
            self.client.post(url, headers=self.as_lea, json=_td("urn:x")).status_code, 403
        )
        self.assertEqual(
            self.client.delete(f"/api/things/{PUMP}", headers=self.as_lea).status_code, 200
        )
        left = self._rows(f"SELECT tenant_id, group_id FROM things WHERE id = '{PUMP}'")
        self.assertEqual(left, [("beta", group_id)])
        # Not even the database's owner can mix them up.
        with self.assertRaisesRegex(DBAPIError, "fk_things_group"):
            with all_tenants_scope(), self.sessions() as session:
                session.execute(
                    update(Thing).where(Thing.id == SAFE).values(group_id=group_id),
                    execution_options={"synchronize_session": False},
                )

    def test_tenant_admins_who_administer_a_group_keep_all_rights(self) -> None:
        def promote(session) -> None:
            account = session.get(UserAccount, self.ids["lea"])
            account.role = "admin"

        self._change_as_operator(promote)
        self.assertEqual(self._things(self.as_lea)[SAFE]["access"], "manage")
        created = self.client.post("/api/things", headers=self.as_lea, json=_td("urn:alpha:new"))
        self.assertEqual(created.status_code, 201)
        self.assertIsNone(self._group_of("urn:alpha:new"))


class AgentTestCase(GroupAdminCase):
    def _call(self, actor: Actor, tool, **arguments):
        async def run():
            with tenant_scope("alpha"), actor_scope(actor):
                return await tool.ainvoke(arguments)

        with patch(
            "wotbot.agent.tools.wot_registry.get_session_factory", return_value=self.sessions
        ):
            return asyncio.run(run())

    def test_the_agent_offers_them_what_they_may_do(self) -> None:
        offered = {name for name in TOOL_SCOPES if tool_allowed(name, self.lea)}
        member = {name for name in TOOL_SCOPES if tool_allowed(name, self.max)}
        self.assertEqual(offered - member, set(GROUP_ADMIN_TOOLS))
        with actor_scope(self.lea):
            self.assertIn("admin of one or more groups", rights_note())
        with actor_scope(self.max):
            self.assertNotIn("admin of one or more groups", rights_note())

    def test_the_agent_changes_only_the_things_of_their_group(self) -> None:
        changed = {**_td(PUMP), "title": "changed"}
        self.assertEqual(
            self._call(self.lea, things_upsert, thing_id=PUMP, document=changed)["title"], "changed"
        )
        new = self._call(self.lea, things_upsert, thing_id="urn:n", document=_td("urn:n"))
        self.assertEqual((new["id"], self._group_of("urn:n")), ("urn:n", self.lakeside))
        for actor, thing_id in ((self.lea, WEIR), (self.lea, SAFE), (self.max, PUMP)):
            document = {**_td(thing_id), "title": "stolen"}
            with self.subTest(thing_id):
                answer = str(
                    self._refused(actor, things_upsert, thing_id=thing_id, document=document)
                )
                self.assertRegex(answer, "not belong|already exists|lacks the rights")
        with patch(
            "wotbot.agent.tools.wot_registry.interrupt", return_value={"approved": True}
        ) as asked:
            self._refused(self.lea, things_delete, thing_id=WEIR)
        asked.assert_called_once()
        self.assertEqual(self._rows("SELECT id FROM things WHERE title = 'stolen'"), [])
        self.assertEqual(len(self._rows(f"SELECT 1 FROM things WHERE id = '{WEIR}'")), 1)

    def _refused(self, actor: Actor, tool, **arguments):
        try:
            return self._call(actor, tool, **arguments)
        except Exception as exc:  # noqa: BLE001  (a tool may raise or answer)
            return exc
