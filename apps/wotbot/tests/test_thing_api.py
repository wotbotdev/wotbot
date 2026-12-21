"""The Thing API for external software: personal API keys and subscription leases."""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, patch

import pytest

from tests.test_thing_sharing import _OK, HEATER, LAMP, SAFE, SharedThings
from wotbot.api_keys.store import create_api_key
from wotbot.clients.wot_runtime import WotRuntimeClient
from wotbot.tenants import tenant_scope

pytestmark = pytest.mark.skipif(
    not os.getenv("WOTBOT_TEST_DATABASE_URL"),
    reason="WOTBOT_TEST_DATABASE_URL is required for Postgres Thing API tests",
)


class ThingApiTestCase(SharedThings):
    def _key(self, name: str, scopes: list[str]) -> dict[str, str]:
        with tenant_scope("alpha"), self.sessions() as session:
            _, raw = create_api_key(
                session,
                self.ids[name],
                f"{name}'s integration",
                scopes,
                tenant_id="alpha",
                owner_user_id=self.ids[name],
            )
        return {"Authorization": f"Bearer {raw}"}

    def test_personal_api_keys_reach_things_with_their_owners_shares(self) -> None:
        # What an n8n workflow or a script would hold: a key of Mia's.
        mia = self._key("mia", ["things:read", "things:operate"])
        reader = self._key("mia", ["things:read"])
        agent_only = self._key("mia", ["agent:invoke"])
        toggle = {"action_name": "toggle"}
        read = {"property_name": "on"}
        with patch.object(WotRuntimeClient, "_request", AsyncMock(return_value=_OK)) as runtime:
            post = self.client.post
            calls = {
                "invoke the heater": post(
                    "/api/wot/runtime/invoke-action",
                    headers=mia,
                    json={"thing_id": HEATER, **toggle},
                ),
                "invoke the lamp shared to view": post(
                    "/api/wot/runtime/invoke-action", headers=mia, json={"thing_id": LAMP, **toggle}
                ),
                "read the lamp": post(
                    "/api/wot/runtime/read-property", headers=mia, json={"thing_id": LAMP, **read}
                ),
                "read the unshared safe": post(
                    "/api/wot/runtime/read-property", headers=mia, json={"thing_id": SAFE, **read}
                ),
                "invoke with a read-only key": post(
                    "/api/wot/runtime/invoke-action",
                    headers=reader,
                    json={"thing_id": HEATER, **toggle},
                ),
                "read with an agent-only key": post(
                    "/api/wot/runtime/read-property",
                    headers=agent_only,
                    json={"thing_id": LAMP, **read},
                ),
                "no key": post("/api/wot/runtime/read-property", json={"thing_id": LAMP, **read}),
            }
        self.assertEqual(
            {name: response.status_code for name, response in calls.items()},
            {
                "invoke the heater": 200,
                "invoke the lamp shared to view": 403,
                "read the lamp": 200,
                "read the unshared safe": 404,
                "invoke with a read-only key": 403,
                "read with an agent-only key": 403,
                "no key": 401,
            },
        )
        self.assertEqual(runtime.await_count, 2)

    def test_only_the_owner_renews_a_subscription(self) -> None:
        mia = self._key("mia", ["things:read"])
        max_ = self._key("max", ["things:read"])
        renewed: list[str] = []

        async def runtime(_, method, path, payload=None, **kwargs):
            if path == "/runtime/subscription-status":
                return {
                    "exists": payload["subscription_id"] == "sub-1",
                    "thingId": LAMP,
                    "namespace": f"user:alpha:{self.ids['mia']}",
                }
            if path == "/runtime/renew-subscription":
                renewed.append(payload["subscription_id"])
                return {"renewed": True, "expiresAt": "2026-12-21T19:00:00.000Z"}
            raise AssertionError(path)

        with patch.object(WotRuntimeClient, "_request", runtime):
            post = self.client.post
            own = post(
                "/api/wot/runtime/renew-subscription",
                headers=mia,
                json={"subscription_id": "sub-1"},
            )
            foreign = post(
                "/api/wot/runtime/renew-subscription",
                headers=max_,
                json={"subscription_id": "sub-1"},
            )
            gone = post(
                "/api/wot/runtime/renew-subscription",
                headers=mia,
                json={"subscription_id": "sub-2"},
            )
        self.assertEqual(own.status_code, 200, own.text)
        self.assertEqual(own.json(), {"renewed": True, "expiresAt": "2026-12-21T19:00:00.000Z"})
        self.assertEqual(foreign.json(), {"renewed": False})
        self.assertEqual(gone.json(), {"renewed": False})
        self.assertEqual(renewed, ["sub-1"])

    def test_an_open_event_stream_keeps_its_subscriptions_alive(self) -> None:
        mia = self._key("mia", ["things:read"])
        fake = AsyncMock()
        fake.xread.return_value = []
        renewed: list[str] = []

        async def runtime(_, method, path, payload=None, **kwargs):
            identifier = payload["subscription_id"]
            if path == "/runtime/subscription-status":
                return {
                    "exists": True,
                    "thingId": identifier,
                    "namespace": f"user:alpha:{self.ids['mia']}",
                }
            if path == "/runtime/renew-subscription":
                renewed.append(identifier)
                # The lamp's subscription lapsed before the first renewal; the
                # heater's is renewed once and then ends too.
                return {"renewed": identifier == HEATER and renewed.count(HEATER) == 1}
            raise AssertionError(path)

        with (
            patch.object(WotRuntimeClient, "_request", runtime),
            patch("wotbot.api.wot_runtime.redis.from_url", return_value=fake),
            patch("wotbot.api.wot_runtime._RENEW_INTERVAL_SECONDS", 0.0),
        ):
            response = self.client.get(
                f"/api/wot/runtime/events?subscriptions={LAMP},{HEATER}", headers=mia
            )
        self.assertEqual(response.status_code, 200, response.text)
        # The stream renews after every read and ends when nothing is left to renew.
        self.assertEqual(sorted(renewed[:2]), sorted([LAMP, HEATER]))
        self.assertEqual(renewed[2:], [HEATER])
        self.assertEqual(fake.xread.await_count, 2)
