"""Shared panels: who opens them, and what they do with devices for whom."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from tests.test_group_admins import PUMP, GroupAdminCase
from tests.test_thing_sharing import (
    _OK,
    HEATER,
    LAMP,
    SAFE,
    pytestmark,  # noqa: F401  (skips without a test database)
)
from wotbot.auth.actor import OPERATOR, Actor, actor_scope
from wotbot.catalog.models import Thing
from wotbot.catalog.sharing import Share, replace_shares
from wotbot.clients.wot_runtime import WotRuntimeClient
from wotbot.mcp.panels import get_panel, search_panels
from wotbot.panels.access import allowed_capabilities, covers
from wotbot.panels.models import Panel, PanelShare
from wotbot.panels.service import PanelService
from wotbot.tenants import all_tenants_scope, tenant_scope
from wotbot.tenants.audit import PlatformAudit
from wotbot.tenants.store import update_tenant
from wotbot.users.groups import delete_group, remove_member
from wotbot.users.models import UserAccount

BOTH = ["readProperty", "observeProperty", "invokeAction"]


def test_allowed_capabilities_combine_creator_viewer_and_approval() -> None:
    declared = [{"thingId": "a", "ops": BOTH, "affordances": ["on", "off"]}]
    approved = [{"thingId": "a", "ops": ["invokeAction"], "affordances": ["on", "boost"]}]

    def allowed(level="use", creator="use", viewer=None, approved=()):
        entries = allowed_capabilities(
            declared,
            level=level,
            approved=approved,
            creator={"a": creator} if creator else {},
            viewer={"a": viewer} if viewer else {},
        )
        return [(sorted(entry["ops"]), entry["affordances"]) for entry in entries]

    reads = ["observeProperty", "readProperty"]
    assert allowed() == []
    assert allowed(viewer="use") == [(sorted(BOTH), ["on", "off"])]
    assert allowed(viewer="view") == [(reads, ["on", "off"])]
    assert allowed(viewer="manage", level="view") == [(reads, ["on", "off"])]
    assert allowed(viewer="manage", creator="view") == [(reads, ["on", "off"])]
    assert allowed(viewer="manage", creator=None, approved=approved) == []
    # Only what both the panel and the approval name.
    assert allowed(approved=approved) == [(["invokeAction"], ["on"])]
    assert allowed(approved=approved, creator="view") == []


def test_covers_notices_what_was_not_approved() -> None:
    lamp = {"thingId": "a", "ops": ["readProperty"], "affordances": ["on"]}
    assert covers([lamp], [lamp])
    assert covers([{**lamp, "affordances": []}], [lamp])
    for wider in (
        {**lamp, "thingId": "b"},
        {**lamp, "ops": BOTH},
        {**lamp, "affordances": ["on", "off"]},
        {**lamp, "affordances": []},
    ):
        assert not covers([lamp], [lamp, wider])


class PanelSharingCase(GroupAdminCase):
    """Besides ``GroupAdminCase``: Mia is in Lakeside with Max. Rita is not."""

    def setUp(self) -> None:
        super().setUp()
        from wotbot.users.groups import add_member

        with tenant_scope("alpha"), actor_scope(OPERATOR), self.sessions() as session:
            add_member(session, self.lakeside, self.ids["mia"])
            session.commit()
        self.as_mia = self._signed_in(self.mia)

    def _panel(self, actor: Actor, *entries: tuple[str, list[str]]) -> str:
        with tenant_scope("alpha"), actor_scope(actor), self.sessions() as session:
            return PanelService(session).create_panel(
                title="Heating",
                html="<p>heating</p>",
                capabilities=self._capabilities(*entries),
                source_thread_id="thread-1",
            )["id"]

    @staticmethod
    def _capabilities(*entries: tuple[str, list[str]]) -> list[dict]:
        return [{"thingId": thing_id, "ops": ops} for thing_id, ops in entries]

    def _share_panel(self, headers, panel_id: str, *shares: dict, **more) -> int:
        path = f"/api/panels/{panel_id}/shares"
        current = self.client.get(path, headers=headers)
        if current.status_code != 200:
            return current.status_code
        body = {"shares": shares, "version_id": current.json()["version_id"], **more}
        self.response = self.client.put(path, headers=headers, json=body)
        return self.response.status_code

    def _call(self, headers, panel_id: str, op: str, thing_id: str) -> int:
        path, field = {
            "read": ("read-property", "property_name"),
            "act": ("invoke-action", "action_name"),
            "write": ("write-property", "property_name"),
            "observe": ("observe-property", "property_name"),
        }[op]
        with patch.object(WotRuntimeClient, "_request", AsyncMock(return_value=_OK)) as runtime:
            self.runtime = runtime
            self.response = self.client.post(
                f"/api/wot/runtime/{path}",
                headers=headers,
                params={"panel": panel_id, "view_session": "tab"},
                json={"thing_id": thing_id, field: "on"},
            )
        return self.response.status_code

    def _opens(self, headers, panel_id: str) -> bool:
        one = self.client.get(f"/api/panels/{panel_id}", headers=headers).status_code
        page = self.client.get(f"/api/panels/{panel_id}/render", headers=headers).status_code
        listed = self.client.get("/api/panels", headers=headers).json()["items"]
        found = {one == 200, page == 200, panel_id in [item["id"] for item in listed]}
        self.assertEqual(len(found), 1, (one, page, listed))
        return found.pop()

    def _with(self, name: str, level: str = "use", things: bool = False) -> dict:
        return {"user_id": self.ids[name], "level": level, "include_things": things}


class SharingWithoutThings(PanelSharingCase):
    def test_a_panel_is_private_until_shared_and_again_after(self) -> None:
        panel = self._panel(self.mia, (HEATER, BOTH), (LAMP, BOTH))
        self.assertFalse(self._opens(self.as_max, panel))
        self.assertEqual(self._call(self.as_max, panel, "read", LAMP), 404)
        self.assertEqual(self._share_panel(self.as_mia, panel, self._with("max")), 200)
        self.assertTrue(self._opens(self.as_max, panel))
        self.assertFalse(self._opens(self.as_rita, panel))
        # Max may view the lamp himself, and has no access to the heater.
        self.assertEqual(self._call(self.as_max, panel, "read", LAMP), 200)
        self.assertEqual(self._call(self.as_max, panel, "act", LAMP), 403)
        self.assertEqual(self._call(self.as_max, panel, "read", HEATER), 404)
        self.assertEqual(self._share_panel(self.as_mia, panel), 200)
        self.assertFalse(self._opens(self.as_max, panel))
        self.assertEqual(self._call(self.as_max, panel, "read", LAMP), 404)

    def test_members_share_with_their_groups_and_the_people_there_only(self) -> None:
        panel = self._panel(self.mia, (LAMP, BOTH))
        sharing = self.client.get(f"/api/panels/{panel}/shares", headers=self.as_mia).json()
        whom = sharing["may_share_with"]
        self.assertFalse(whom["everyone"])
        self.assertEqual([group["id"] for group in whom["groups"]], [self.lakeside])
        self.assertEqual({p["id"] for p in whom["people"]}, {self.ids["max"], self.ids["lea"]})
        self.assertFalse(sharing["may_include_things"])
        for stranger in (
            self._with("rita"),
            {"group_id": self.riverside, "level": "view"},
            {"level": "view"},
            {"user_id": self.beta_user, "level": "view"},
        ):
            self.assertEqual(self._share_panel(self.as_mia, panel, stranger), 403, stranger)
        everyone = {"level": "view"}
        self.assertEqual(self._share_panel(self.as_ada, panel, everyone), 200)
        self.assertTrue(self._opens(self.as_rita, panel))
        # Mia may leave the admin's share as it is, but not raise it.
        self.assertEqual(self._share_panel(self.as_mia, panel, everyone, self._with("max")), 200)
        self.assertEqual(self._share_panel(self.as_mia, panel, {"level": "use"}), 403)

    def test_only_owner_and_admins_change_share_or_see_the_past(self) -> None:
        panel = self._panel(self.mia, (LAMP, BOTH))
        self._share_panel(self.as_mia, panel, self._with("max"), self._with("lea"))
        for headers in (self.as_max, self.as_lea):
            self.assertEqual(self._share_panel(headers, panel, self._with("max")), 403)
            versions = self.client.get(f"/api/panels/{panel}/versions", headers=headers)
            self.assertEqual(versions.status_code, 403)
        with tenant_scope("alpha"), actor_scope(self.max), self.sessions() as session:
            shown = PanelService(session).get_panel(panel)
            self.assertEqual((shown["access"], shown["source_thread_id"]), ("use", None))
            copy = PanelService(session).for_edit(panel)
            self.assertIsNone(copy["base_version_id"])
            self.assertIn("copy", copy["note"])
            with self.assertRaisesRegex(Exception, "shared with you"):
                PanelService(session).update_panel(panel, html="<p>mine</p>")

    def test_the_agents_tools_find_shared_panels(self) -> None:
        panel = self._panel(self.mia, (LAMP, BOTH))

        def found(actor: Actor) -> list[str]:
            with tenant_scope("alpha"), actor_scope(actor):
                rows, _ = search_panels(actor, query=None, thing_id=None, before=None, limit=5)
            return [row["panelId"] for row in rows]

        self.assertEqual(found(self.max), [])
        self._share_panel(self.as_mia, panel, {"group_id": self.lakeside, "level": "view"})
        self.assertEqual(found(self.max), [panel])
        self.assertEqual(found(self.rita), [])
        from wotbot.core.config import get_settings

        with tenant_scope("alpha"), actor_scope(self.max):
            opened = get_panel(self.max, panel, get_settings())
        self.assertNotIn("viewUrl", opened)
        self.assertTrue(opened["embedUrl"].endswith(f"/embed/panels/{panel}?tenant=alpha"))

    def test_an_admin_gains_and_lends_nothing_by_opening_a_panel(self) -> None:
        # The panel declares the safe, which Mia has no access to.
        panel = self._panel(self.mia, (SAFE, BOTH), (HEATER, BOTH), (LAMP, BOTH))
        self.assertEqual(self._call(self.as_ada, panel, "act", SAFE), 404)
        self.assertEqual(self._call(self.as_ada, panel, "act", LAMP), 403)
        self.assertEqual(self._call(self.as_ada, panel, "act", HEATER), 200)

    def test_calls_stay_within_what_the_panel_declares(self) -> None:
        panel = self._panel(self.mia, (HEATER, ["readProperty"]))
        self.assertEqual(self._call(self.as_mia, panel, "read", HEATER), 200)
        self.assertEqual(self._call(self.as_mia, panel, "act", HEATER), 403)
        self.assertEqual(self._call(self.as_mia, panel, "read", LAMP), 404)
        self.assertEqual(self._call(self.as_mia, "missing", "read", HEATER), 404)
        # Code and keys use their own rights instead.
        self.assertEqual(self._call(self._token(self.mia), panel, "read", HEATER), 403)


class SharingWithThings(PanelSharingCase):
    def test_a_share_can_include_things_the_person_has_no_access_to(self) -> None:
        panel = self._panel(self.ada, (SAFE, BOTH))
        self.assertEqual(self._share_panel(self.as_ada, panel, self._with("max")), 200)
        self.assertEqual(self._call(self.as_max, panel, "read", SAFE), 404)
        self.assertEqual(self._share_panel(self.as_ada, panel, self._with("max", things=True)), 200)
        self.assertEqual(self._call(self.as_max, panel, "read", SAFE), 200)
        self.assertEqual(self._call(self.as_max, panel, "act", SAFE), 200)
        # Only through the panel.
        self.assertNotIn(SAFE, self._things(self.as_max))
        with patch.object(WotRuntimeClient, "_request", AsyncMock(return_value=_OK)):
            direct = self.client.post(
                "/api/wot/runtime/read-property",
                headers=self.as_max,
                json={"thing_id": SAFE, "property_name": "on"},
            )
        self.assertEqual(direct.status_code, 404)

    def test_view_reads_but_never_operates(self) -> None:
        panel = self._panel(self.ada, (SAFE, [*BOTH, "writeProperty"]))
        self._share_panel(self.as_ada, panel, self._with("max", "view", things=True))
        self.assertEqual(self._call(self.as_max, panel, "read", SAFE), 200)
        for op in ("act", "write"):
            self.assertEqual(self._call(self.as_max, panel, op, SAFE), 403)
            self.assertIn("shared with you to view", self.response.json()["detail"])
        shown = self.client.get(f"/api/panels/{panel}", headers=self.as_max).json()
        self.assertEqual(shown["capabilities"][0]["ops"], ["readProperty", "observeProperty"])

    def test_a_wider_share_without_things_does_not_widen_one_with_them(self) -> None:
        panel = self._panel(self.ada, (SAFE, BOTH))
        self._share_panel(
            self.as_ada, panel, self._with("max", "view", things=True), {"level": "use"}
        )
        self.assertEqual(self._call(self.as_max, panel, "read", SAFE), 200)
        self.assertEqual(self._call(self.as_max, panel, "act", SAFE), 403)

    def test_only_who_manages_the_things_may_include_them(self) -> None:
        mias = self._panel(self.mia, (HEATER, BOTH))
        self.assertEqual(self._share_panel(self.as_mia, mias, self._with("max", things=True)), 403)
        # Lea manages the pump, and shares it with the people of Lakeside only.
        leas = self._panel(self.lea, (PUMP, BOTH))
        self.assertEqual(self._share_panel(self.as_lea, leas, self._with("max", things=True)), 200)
        self.assertEqual(self._call(self.as_max, leas, "act", PUMP), 200)
        self.assertEqual(self._call(self.as_lea, leas, "act", PUMP), 200)
        self.assertEqual(self._share_panel(self.as_lea, leas, self._with("rita", things=True)), 403)
        mixed = self._panel(self.lea, (PUMP, BOTH), (LAMP, BOTH))
        self.assertEqual(self._share_panel(self.as_lea, mixed, self._with("max", things=True)), 403)
        self.assertEqual(self._share_panel(self.as_lea, mixed, self._with("max")), 200)

    def test_things_added_later_need_a_new_approval(self) -> None:
        panel = self._panel(self.ada, (HEATER, ["readProperty"]))
        share = self._with("max", things=True)
        self._share_panel(self.as_ada, panel, share)
        before = self.client.get(f"/api/panels/{panel}/shares", headers=self.as_ada).json()
        wider = self._capabilities((HEATER, BOTH), (SAFE, ["readProperty"]))
        patched = self.client.patch(
            f"/api/panels/{panel}", headers=self.as_ada, json={"capabilities": wider}
        )
        self.assertEqual(patched.status_code, 200)
        self.assertEqual(self._call(self.as_max, panel, "read", HEATER), 200)
        self.assertEqual(self._call(self.as_max, panel, "act", HEATER), 403)
        self.assertEqual(self._call(self.as_max, panel, "read", SAFE), 404)
        # Approving what one saw before the change is refused.
        stale = self.client.put(
            f"/api/panels/{panel}/shares",
            headers=self.as_ada,
            json={"shares": [share], "version_id": before["version_id"], "approve_changes": True},
        )
        self.assertEqual(stale.status_code, 409)
        # Saving other shares does not approve anything by the way.
        self._share_panel(self.as_ada, panel, share, self._with("mia"))
        outdated = {s["user_id"]: s["outdated"] for s in self.response.json()["shares"]}
        self.assertEqual(outdated, {self.ids["max"]: True, self.ids["mia"]: False})
        self.assertEqual(self._call(self.as_max, panel, "read", SAFE), 404)
        self._share_panel(self.as_ada, panel, share, approve_changes=True)
        self.assertEqual(self._call(self.as_max, panel, "read", SAFE), 200)

    def test_the_panel_loses_what_its_creator_loses(self) -> None:
        panel = self._panel(self.mia, (HEATER, BOTH))
        self._share_panel(self.as_ada, panel, self._with("max", things=True))
        self.assertEqual(self._call(self.as_max, panel, "act", HEATER), 200)
        with tenant_scope("alpha"), actor_scope(OPERATOR), self.sessions() as session:
            replace_shares(session, HEATER, [Share(self.ids["mia"], "view")], created_by=None)
            session.commit()
        self.assertEqual(self._call(self.as_max, panel, "act", HEATER), 403)
        self.assertEqual(self._call(self.as_max, panel, "read", HEATER), 200)
        with tenant_scope("alpha"), actor_scope(OPERATOR), self.sessions() as session:
            session.get(UserAccount, self.ids["mia"]).is_active = False
            session.commit()
        self.assertEqual(self._call(self.as_max, panel, "read", HEATER), 404)
        # Its page still opens, and an admin gets no further with it either.
        self.assertTrue(self._opens(self.as_max, panel))
        self.assertEqual(self._call(self.as_ada, panel, "read", HEATER), 404)

    def test_former_group_members_and_deleted_groups_lose_the_panel(self) -> None:
        panel = self._panel(self.ada, (SAFE, BOTH))
        group = {"group_id": self.lakeside, "level": "use", "include_things": True}
        self._share_panel(self.as_ada, panel, group)
        self.assertEqual(self._call(self.as_max, panel, "act", SAFE), 200)
        self.assertEqual(self._call(self.as_rita, panel, "act", SAFE), 404)
        with tenant_scope("alpha"), actor_scope(OPERATOR), self.sessions() as session:
            remove_member(session, self.lakeside, self.ids["max"])
            session.commit()
        self.assertEqual(self._call(self.as_max, panel, "act", SAFE), 404)
        self.assertEqual(self._call(self.as_mia, panel, "act", SAFE), 200)
        with tenant_scope("alpha"), actor_scope(OPERATOR), self.sessions() as session:
            delete_group(session, self.lakeside)
            session.commit()
        # The share went with the group instead of opening up to everyone.
        self.assertEqual(self._call(self.as_mia, panel, "act", SAFE), 404)
        with all_tenants_scope(), self.sessions() as session:
            self.assertEqual(session.scalars(select(PanelShare)).all(), [])

    def test_other_tenants_never_reach_a_shared_panel(self) -> None:
        panel = self._panel(self.ada, (SAFE, BOTH))
        self._share_panel(self.as_ada, panel, {"level": "use", "include_things": True})
        with tenant_scope("beta"):
            from datetime import timedelta

            from wotbot.users.store import create_session

            with self.sessions() as session:
                token, _ = create_session(session, self.beta_user, ttl=timedelta(minutes=5))
                session.commit()
        as_bea = {"Authorization": f"Bearer {token}"}
        self.assertFalse(self._opens(as_bea, panel))
        self.assertEqual(self._call(as_bea, panel, "read", SAFE), 404)

    def test_disabling_panels_stops_their_calls(self) -> None:
        panel = self._panel(self.ada, (SAFE, BOTH))
        with self.sessions() as session:
            update_tenant(session, "alpha", features={"panels": False})
            session.commit()
        self.assertEqual(self._call(self.as_ada, panel, "read", SAFE), 404)

    def test_it_is_recorded_who_operated_what_through_which_panel(self) -> None:
        panel = self._panel(self.ada, (SAFE, BOTH))
        self._share_panel(self.as_ada, panel, self._with("max", things=True))
        self._call(self.as_max, panel, "read", SAFE)
        self._call(self.as_max, panel, "write", SAFE)  # refused
        self._call(self.as_max, panel, "act", SAFE)
        with self.sessions() as session:
            rows = [
                (row.actor, row.tenant_id, row.action, row.resource_id)
                for row in session.scalars(select(PlatformAudit).order_by(PlatformAudit.created_at))
            ]
        self.assertEqual(
            rows,
            [
                (f"user/{self.ids['ada']}", "alpha", "panel.share", panel),
                (
                    f"user/{self.ids['max']}",
                    "alpha",
                    "panel.invokeAction",
                    f"{panel} {SAFE} on",
                ),
            ],
        )

    def test_subscriptions_belong_to_one_person_and_page(self) -> None:
        panel = self._panel(self.ada, (SAFE, BOTH))
        self._share_panel(self.as_ada, panel, {"level": "use", "include_things": True})

        def namespace(headers) -> str:
            self.assertEqual(self._call(headers, panel, "observe", SAFE), 200)
            return self.runtime.await_args.args[2]["subscription_namespace"]

        spaces = {namespace(h) for h in (self.as_ada, self.as_max, self.as_mia, self.as_max)}
        self.assertEqual(len(spaces), 3)
        self.assertTrue(all(space.startswith("view:alpha:") for space in spaces))

    def test_sharing_ends_with_the_panel(self) -> None:
        panel = self._panel(self.ada, (SAFE, BOTH))
        self._share_panel(self.as_ada, panel, self._with("max", things=True))
        self.assertEqual(
            self.client.delete(f"/api/panels/{panel}", headers=self.as_ada).status_code, 200
        )
        with all_tenants_scope(), self.sessions() as session:
            self.assertEqual(session.scalars(select(PanelShare)).all(), [])
            self.assertIsNone(session.get(Panel, panel))
            self.assertIsNotNone(session.scalar(select(Thing.id).where(Thing.id == SAFE)))
