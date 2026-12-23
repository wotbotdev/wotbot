"""Things shared with a group are its members' only, and never everybody's."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.test_thing_sharing import (
    _OK,
    HEATER,
    LAMP,
    SAFE,
    SharedThings,
    _HashEmbeddings,
    _nothing,
    _td,
    pytestmark,  # noqa: F401  (skips without a test database)
)
from wotbot.auth import actor as actor_module
from wotbot.auth.actor import OPERATOR, actor_scope
from wotbot.catalog.sharing import (
    Share,
    ThingNotUsableError,
    replace_shares,
    require_usable_thing,
)
from wotbot.catalog.store import create_thing
from wotbot.clients.wot_runtime import WotRuntimeClient
from wotbot.core.config import get_settings
from wotbot.core.database import get_connection_pool
from wotbot.search.vector_store import SearchIndexDocument, SearchVectorStore
from wotbot.tenants import tenant_scope
from wotbot.tenants.store import delete_tenant
from wotbot.tenants.visibility import ThingNotVisibleError, visible_thing_ids
from wotbot.users.group_router import router as groups_router
from wotbot.users.groups import add_member, create_group, delete_group, remove_member
from wotbot.users.router import router as users_router
from wotbot.users.store import create_user


class GroupTestCase(SharedThings):
    """As in ``SharedThings``; besides, Max is in the group Workshop, with which
    the safe is shared to use and the lamp (everyone may view it) as well."""

    def setUp(self) -> None:
        super().setUp()
        self.client.app.include_router(users_router)
        self.client.app.include_router(groups_router)
        with tenant_scope("alpha"), actor_scope(self.ada), self.sessions() as session:
            self.workshop = create_group(session, name="Workshop").id
            add_member(session, self.workshop, self.ids["max"])
            everyone, workshop = Share(None, "view"), Share(None, "use", self.workshop)
            replace_shares(session, SAFE, [workshop], created_by=None)
            replace_shares(session, LAMP, [everyone, workshop], created_by=None)
            session.commit()

    def _listed(self, actor) -> dict[str, dict]:
        response = self.client.get("/api/things", headers=self._signed_in(actor))
        self.assertEqual(response.status_code, 200, response.text)
        return {item["id"]: item for item in response.json()["items"]}


class GroupSharingTestCase(GroupTestCase):
    def test_only_its_members_see_what_is_shared_with_a_group(self) -> None:
        self.assertEqual(self._seen_by(self.max), [LAMP, SAFE])
        self.assertEqual(self._seen_by(self.mia), [HEATER, LAMP])
        with tenant_scope("alpha"), actor_scope(self.max):
            self.assertEqual(visible_thing_ids(), [LAMP, SAFE])

    def test_without_an_actor_a_group_share_shows_nothing(self) -> None:
        with patch.object(actor_module, "_unbound", None):
            self.assertEqual(self._seen_by(None), [LAMP])
            with tenant_scope("alpha"), _nothing(), self.sessions() as session:
                shares = session.execute(text("SELECT group_id FROM thing_shares")).scalars().all()
        self.assertEqual(shares, [None])

    def test_a_group_may_use_a_thing_that_others_only_view(self) -> None:
        with tenant_scope("alpha"), actor_scope(self.max):
            require_usable_thing(LAMP)
            require_usable_thing(SAFE)
        with tenant_scope("alpha"), actor_scope(self.mia):
            with self.assertRaises(ThingNotUsableError):
                require_usable_thing(LAMP)
            with self.assertRaises(ThingNotVisibleError):
                require_usable_thing(SAFE)
        self.assertEqual(
            {thing: item["access"] for thing, item in self._listed(self.max).items()},
            {LAMP: "use", SAFE: "use"},
        )
        self.assertEqual(
            {thing: item["access"] for thing, item in self._listed(self.mia).items()},
            {LAMP: "view", HEATER: "use"},
        )

    def test_device_calls_follow_group_shares(self) -> None:
        with patch.object(WotRuntimeClient, "_request", AsyncMock(return_value=_OK)) as runtime:
            statuses = [
                self.client.post(
                    "/api/wot/runtime/invoke-action",
                    headers=self._token(actor),
                    json={"thing_id": thing_id, "action_name": "toggle"},
                ).status_code
                for actor, thing_id in (
                    (self.max, SAFE),
                    (self.max, LAMP),
                    (self.mia, SAFE),
                    (self.mia, LAMP),
                )
            ]
        self.assertEqual(statuses, [200, 200, 404, 403])
        self.assertEqual(runtime.await_count, 2)

    def test_read_only_properties_are_refused_before_the_runtime(self) -> None:
        meter = "urn:alpha:meter"
        form = {"href": "http://meter.example/level", "op": ["readproperty"]}
        document = {
            **_td(meter),
            "properties": {
                "level": {"type": "number", "readOnly": True, "forms": [form]},
                "setpoint": {"type": "number", "forms": [{"href": "http://meter.example/sp"}]},
            },
            "actions": {"calibrate": {"forms": [{"href": "http://meter.example/cal"}]}},
        }
        with tenant_scope("alpha"), actor_scope(self.ada), self.sessions() as session:
            create_thing(session, document)
            replace_shares(session, meter, [Share(None, "use", self.workshop)], created_by=None)
            session.commit()

        def write(name: str):
            return self.client.post(
                "/api/wot/runtime/write-property",
                headers=self._token(self.max),
                json={"thing_id": meter, "property_name": name, "value": 1},
            )

        with patch.object(WotRuntimeClient, "_request", AsyncMock(return_value=_OK)) as runtime:
            read_only, writable = write("level"), write("setpoint")
        self.assertEqual((read_only.status_code, writable.status_code), (403, 200))
        detail = read_only.json()["detail"]
        self.assertIn("read-only", detail)
        self.assertIn("calibrate", detail)
        self.assertEqual(runtime.await_count, 1)

    def test_search_follows_group_shares(self) -> None:
        dimensions = get_settings().search_vector_dimensions
        store = SearchVectorStore(
            embeddings=_HashEmbeddings(dimensions),
            embedding_dimensions=dimensions,
            session_factory=self.sessions,
        )

        async def run(actor, operation):
            with tenant_scope("alpha"), actor_scope(actor):
                return await operation()

        def found(actor) -> list[str]:
            matches = asyncio.run(run(actor, lambda: store.query_similar("device", limit=10)))
            return sorted(match.metadata["id"] for match in matches)

        for thing_id in (LAMP, HEATER, SAFE):
            chunk = (f"{thing_id}#0", SearchIndexDocument(thing_id, {"id": thing_id}))
            asyncio.run(
                run(
                    OPERATOR,
                    lambda thing_id=thing_id, chunk=chunk: store.replace_thing_chunks(
                        thing_id, [chunk]
                    ),
                )
            )
        self.assertEqual(found(self.max), [LAMP, SAFE])
        self.assertEqual(found(self.mia), [HEATER, LAMP])

    def test_access_ends_with_the_membership(self) -> None:
        with tenant_scope("alpha"), actor_scope(self.ada), self.sessions() as session:
            self.assertTrue(remove_member(session, self.workshop, self.ids["max"]))
            session.commit()
        self.assertEqual(self._seen_by(self.max), [LAMP])
        with tenant_scope("alpha"), actor_scope(self.max):
            with self.assertRaises(ThingNotUsableError):
                require_usable_thing(LAMP)

    def test_deleting_a_group_takes_its_shares_along(self) -> None:
        with tenant_scope("alpha"), actor_scope(self.ada), self.sessions() as session:
            self.assertTrue(delete_group(session, self.workshop))
            session.commit()
            left = session.execute(
                text("SELECT thing_id, user_id, group_id FROM thing_shares ORDER BY thing_id")
            ).all()
        # Not left behind without a grantee, which would share them with everyone.
        self.assertEqual(
            [tuple(row) for row in left], [(HEATER, self.ids["mia"], None), (LAMP, None, None)]
        )
        self.assertEqual(self._seen_by(self.max), [LAMP])
        self.assertEqual(self._seen_by(self.mia), [HEATER, LAMP])

    def test_members_cannot_change_groups_even_with_raw_sql(self) -> None:
        join = text(
            "INSERT INTO group_members (tenant_id, group_id, user_id) "
            f"VALUES ('alpha', '{self.workshop}', '{self.ids['mia']}')"
        )
        with tenant_scope("alpha"), actor_scope(self.mia), self.sessions() as session:
            for refused in (
                join,
                text("INSERT INTO user_groups (tenant_id, id, name) VALUES ('alpha', 'g', 'G')"),
            ):
                with self.assertRaisesRegex(DBAPIError, "row-level security"):
                    session.execute(refused)
                session.rollback()
            # Nor learn which groups exist and who is in them.
            for table in ("user_groups", "group_members"):
                rows = session.execute(text(f"SELECT count(*) FROM {table}")).scalar()
                self.assertEqual(rows, 0, table)
        with tenant_scope("alpha"), actor_scope(self.max), self.sessions() as session:
            removed = session.execute(text("DELETE FROM group_members")).rowcount
            removed += session.execute(text("DELETE FROM user_groups")).rowcount
            session.commit()
        self.assertEqual(removed, 0)
        self.assertEqual(self._seen_by(self.max), [LAMP, SAFE])

    def test_a_share_names_one_grantee(self) -> None:
        with get_connection_pool().connection() as connection:
            with self.assertRaisesRegex(Exception, "ck_thing_shares_grantee"):
                connection.execute(
                    "INSERT INTO thing_shares (tenant_id, thing_id, user_id, group_id, level) "
                    "VALUES ('alpha', %s, %s, %s, 'view')",
                    (HEATER, self.ids["max"], self.workshop),
                )
            connection.rollback()


class GroupApiTestCase(GroupTestCase):
    def test_admins_manage_groups(self) -> None:
        ada = self._signed_in(self.ada)
        created = self.client.post("/api/groups", headers=ada, json={"name": "  Kitchen "})
        self.assertEqual(created.status_code, 201, created.text)
        url = f"/api/groups/{created.json()['id']}"
        mia = f"{url}/members/{self.ids['mia']}"
        self.assertEqual(self.client.put(mia, headers=ada).status_code, 204)
        self.assertEqual(self.client.put(mia, headers=ada).status_code, 204)  # already in it

        renamed = self.client.patch(url, headers=ada, json={"name": "Canteen"})
        self.assertEqual(renamed.status_code, 200, renamed.text)
        listed = self.client.get("/api/groups", headers=ada).json()["items"]
        self.assertEqual(
            [(group["name"], group["members"]) for group in listed],
            [("Canteen", [self.ids["mia"]]), ("Workshop", [self.ids["max"]])],
        )

        self.assertEqual(self.client.delete(mia, headers=ada).status_code, 204)
        self.assertEqual(self.client.delete(mia, headers=ada).status_code, 404)
        self.assertEqual(self.client.delete(url, headers=ada).status_code, 204)
        self.assertEqual(self.client.delete(url, headers=ada).status_code, 404)

    def test_admins_choose_group_admins_among_the_members(self) -> None:
        ada, url = self._signed_in(self.ada), f"/api/groups/{self.workshop}"
        max_, mia = f"{url}/admins/{self.ids['max']}", f"{url}/admins/{self.ids['mia']}"
        self.assertEqual(self.client.put(max_, headers=ada).status_code, 204)
        self.assertEqual(self.client.put(mia, headers=ada).status_code, 404)  # not a member
        listed = self.client.get("/api/groups", headers=ada).json()["items"]
        self.assertEqual(listed[0]["admins"], [self.ids["max"]])
        self.assertEqual(self.client.delete(max_, headers=ada).status_code, 204)
        listed = self.client.get("/api/groups", headers=ada).json()["items"]
        self.assertEqual(listed[0]["admins"], [])
        # Only a group that takes its members from the login can take its admins from it.
        refused = self.client.patch(url, headers=ada, json={"admin_login_group": "/admins"})
        self.assertEqual(refused.status_code, 422, refused.text)

    def test_members_do_not_manage_or_list_groups(self) -> None:
        max_, url = self._signed_in(self.max), f"/api/groups/{self.workshop}"
        mine = f"{url}/members/{self.ids['mia']}"
        for method, path, body in (
            ("GET", "/api/groups", None),
            ("POST", "/api/groups", {"name": "Mine"}),
            ("PATCH", url, {"name": "Mine"}),
            ("DELETE", url, None),
            ("PUT", mine, None),
            ("DELETE", mine, None),
            ("PUT", f"{url}/admins/{self.ids['max']}", None),
            ("DELETE", f"{url}/admins/{self.ids['max']}", None),
        ):
            with self.subTest(f"{method} {path}"):
                response = self.client.request(method, path, headers=max_, json=body)
                self.assertEqual(response.status_code, 403, response.text)

    def test_names_are_unique_within_a_tenant(self) -> None:
        ada = self._signed_in(self.ada)
        for name, expected in (("workshop", 409), ("   ", 422), ("x" * 129, 422)):
            with self.subTest(name[:10]):
                response = self.client.post("/api/groups", headers=ada, json={"name": name})
                self.assertEqual(response.status_code, expected, response.text)
        other = self.client.post("/api/groups", headers=ada, json={"name": "Kitchen"}).json()
        response = self.client.patch(
            f"/api/groups/{other['id']}", headers=ada, json={"name": "WORKSHOP"}
        )
        self.assertEqual(response.status_code, 409, response.text)
        with tenant_scope("beta"), actor_scope(OPERATOR), self.sessions() as session:
            create_group(session, name="Workshop")
            session.commit()

    def test_groups_stay_in_their_tenant(self) -> None:
        with tenant_scope("beta"), actor_scope(OPERATOR), self.sessions() as session:
            theirs = create_group(session, name="Theirs").id
            session.commit()
        ada, url = self._signed_in(self.ada), f"/api/groups/{theirs}"
        listed = self.client.get("/api/groups", headers=ada).json()["items"]
        self.assertEqual([group["name"] for group in listed], ["Workshop"])
        shares = {"shares": [{"group_id": theirs, "level": "view"}]}
        for method, path, body, expected in (
            ("PATCH", url, {"name": "Ours"}, 404),
            ("DELETE", url, None, 404),
            ("PUT", f"{url}/members/{self.ids['mia']}", None, 404),
            ("PUT", f"/api/groups/{self.workshop}/members/{self.beta_user}", None, 404),
            ("PUT", f"/api/thing-shares/{SAFE}", shares, 422),
        ):
            with self.subTest(f"{method} {path}"):
                response = self.client.request(method, path, headers=ada, json=body)
                self.assertEqual(response.status_code, expected, response.text)

    def test_admins_share_things_with_groups_through_the_api(self) -> None:
        ada, url = self._signed_in(self.ada), f"/api/thing-shares/{HEATER}"
        body = {
            "shares": [
                {"level": "view"},
                {"user_id": self.ids["mia"], "level": "use"},
                {"group_id": self.workshop, "level": "use"},
            ]
        }
        response = self.client.put(url, headers=ada, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            {(s["user_id"], s["group_id"], s["level"]) for s in response.json()["shares"]},
            {
                (None, None, "view"),
                (self.ids["mia"], None, "use"),
                (None, self.workshop, "use"),
            },
        )
        self.assertEqual(
            self._listed(self.ada)[HEATER]["sharing"],
            {"everyone": "view", "groups": 1, "people": 1},
        )
        self.assertEqual(
            self._listed(self.ada)[SAFE]["sharing"], {"everyone": None, "groups": 1, "people": 0}
        )
        twice = {"group_id": self.workshop, "level": "view"}
        for case, shares in {
            "a group twice": [twice, twice],
            "a person and a group in one": [{**twice, "user_id": self.ids["mia"]}],
            "an unknown group": [{"group_id": "g-nobody", "level": "view"}],
        }.items():
            with self.subTest(case):
                refused = self.client.put(url, headers=ada, json={"shares": shares})
                self.assertEqual(refused.status_code, 422, refused.text)

    def test_groups_do_not_keep_a_tenant_from_being_deleted(self) -> None:
        from wotbot.tenants.store import create_tenant

        with self.sessions() as session:
            create_tenant(session, tenant_id="gamma", title="Gamma")
            session.commit()
        with tenant_scope("gamma"), actor_scope(OPERATOR), self.sessions() as session:
            create_group(session, name="Empty")
            session.commit()
        with self.sessions() as session:
            self.assertTrue(delete_tenant(session, "gamma"))
            session.commit()

    def test_a_deleted_user_leaves_their_groups(self) -> None:
        with tenant_scope("alpha"), actor_scope(self.ada), self.sessions() as session:
            guest = create_user(session, email="guest@example.org", role="member").id
            add_member(session, self.workshop, guest)
            session.commit()
        ada = self._signed_in(self.ada)
        self.assertEqual(self.client.delete(f"/api/users/{guest}", headers=ada).status_code, 204)
        listed = self.client.get("/api/groups", headers=ada).json()["items"]
        self.assertEqual(listed[0]["members"], [self.ids["max"]])
