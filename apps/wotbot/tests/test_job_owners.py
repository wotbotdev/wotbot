"""Jobs are private to whoever created them and run with that person's rights."""

from __future__ import annotations

import json
import os
import unittest
from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from tests.tenant_helpers import reset_tenants
from wotbot.api_keys.models import ApiKey
from wotbot.api_keys.store import create_api_key
from wotbot.auth import actor as actor_module
from wotbot.auth.actor import Actor, actor_scope, current_actor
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
from wotbot.core.settings import Settings
from wotbot.clients.wot_runtime import WotRuntimeClient
from wotbot.core.time import utc_now
from wotbot.jobs.access import OWNER_GONE, OWNER_PAUSED
from wotbot.jobs.executor import JobExecutor
from wotbot.jobs.resources.event_subscriptions import EventSubscriptionReconciler
from wotbot.jobs.routes import router as jobs_router
from wotbot.jobs.schemas import CreateJobRequest, EventTrigger
from wotbot.jobs.service import JobService
from wotbot.jobs.stores import JobStore
from wotbot.tenants import tenant_scope
from wotbot.tenants.router import router as tenants_router
from wotbot.tenants.store import create_tenant
from wotbot.users.store import create_session, create_user, get_account

pytestmark = pytest.mark.skipif(
    not os.getenv("WOTBOT_TEST_DATABASE_URL"),
    reason="WOTBOT_TEST_DATABASE_URL is required for Postgres job tests",
)

_REQUEST = CreateJobRequest(
    name="Lamp report",
    action={"kind": "prompt", "prompt": "Report on the lamp"},
    trigger={"kind": "time", "schedule": {"kind": "interval", "interval_seconds": 60}},
)


def _watching(thing: str) -> dict:
    return {
        "action": {"kind": "prompt", "prompt": "Say who came"},
        "trigger": {"kind": "event", "thing_id": f"urn:alpha:{thing}", "event_name": "opened"},
    }


def _close_cached_handles() -> None:
    if get_connection_pool.cache_info().currsize:
        get_connection_pool().close()
    get_connection_pool.cache_clear()
    get_session_factory.cache_clear()
    if get_sqlalchemy_engine.cache_info().currsize:
        get_sqlalchemy_engine().dispose()
    get_sqlalchemy_engine.cache_clear()


def _truncate() -> None:
    with get_connection_pool().connection() as connection:
        reset_tenants(connection)
        connection.commit()


class _Publisher:
    async def publish_job_run(self, job_id: str, *, run_id: str | None = None) -> None:
        return None


class _Runtime:
    """The WoT runtime's subscriptions: one per namespace and event."""

    def __init__(self) -> None:
        self.active: dict[str, tuple[str, str, str]] = {}
        self._started = 0

    async def request(self, _method, path, payload=None, **_kwargs):
        if path == "/runtime/subscribe-event":
            key = (
                payload["subscription_namespace"] or "",
                payload["thing_id"],
                payload["event_name"],
            )
            for subscription_id, active in self.active.items():
                if active == key:
                    return {"subscription": {"subscriptionId": subscription_id}}
            self._started += 1
            self.active[f"s-{self._started}"] = key
            return {"subscription": {"subscriptionId": f"s-{self._started}"}}
        active = self.active.get(payload["subscription_id"])
        if path == "/runtime/subscription-status":
            return {"exists": True, "namespace": active[0]} if active else {"exists": False}
        assert path == "/runtime/remove-subscription"
        self.active.pop(payload["subscription_id"], None)
        return {"removed": active is not None}


class JobOwnersTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._saved_url = os.environ.get("REGISTRY_DATABASE_URL")
        os.environ["REGISTRY_DATABASE_URL"] = os.environ["WOTBOT_TEST_DATABASE_URL"]
        get_settings.cache_clear()
        _close_cached_handles()
        init_db()
        _truncate()
        self.sessions = get_session_factory()
        with self.sessions() as session:
            create_tenant(session, tenant_id="alpha", title="Alpha")
            session.commit()
        self.store = JobStore()
        self.service = JobService(
            Settings(),
            repo=self.store,
            runtime_client=AsyncMock(),
            schedule_manager=AsyncMock(),
            record_store=Mock(),
        )
        app = FastAPI()
        app.state.service = self.service
        app.include_router(jobs_router)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        _truncate()
        _close_cached_handles()
        if self._saved_url is None:
            os.environ.pop("REGISTRY_DATABASE_URL", None)
        else:
            os.environ["REGISTRY_DATABASE_URL"] = self._saved_url
        get_settings.cache_clear()

    def _user(self, email: str, role: str = "member") -> tuple[Actor, dict[str, str]]:
        with tenant_scope("alpha"), self.sessions() as session:
            account = create_user(session, email=email, role=role)
            token, _ = create_session(session, account.id, ttl=timedelta(hours=1))
            session.commit()
        actor = Actor(scopes=frozenset(ROLE_SCOPES[role]), user_id=account.id)
        return actor, {"Authorization": f"Bearer {token}"}

    async def _job_of(self, actor: Actor):
        with tenant_scope("alpha"), actor_scope(actor):
            return await self.store.create_job(_REQUEST, next_run_at=None, subscription_id=None)

    def _listed(self, headers: dict[str, str]) -> list[str]:
        response = self.client.get("/jobs", headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        return [job["id"] for job in response.json()["jobs"]]

    async def test_jobs_are_private_to_their_creator(self) -> None:
        mia, mia_headers = self._user("mia@example.org")
        _, noah_headers = self._user("noah@example.org")
        _, ada_headers = self._user("ada@example.org", "admin")
        job = await self._job_of(mia)
        self.assertEqual(job.owner_user_id, mia.user_id)

        self.assertEqual(self._listed(mia_headers), [job.id])
        self.assertEqual(self._listed(noah_headers), [])
        for method, path, body in (
            ("GET", f"/jobs/{job.id}", None),
            ("PATCH", f"/jobs/{job.id}", {"name": "Mine now"}),
            ("GET", f"/jobs/{job.id}/runs", None),
            ("GET", f"/jobs/{job.id}/run-events", None),
            ("GET", f"/jobs/{job.id}/thread", None),
            ("POST", f"/jobs/{job.id}/run", None),
            ("POST", f"/jobs/{job.id}/cancel", None),
            ("POST", f"/jobs/{job.id}/reply", {"message": "yes"}),
            ("DELETE", f"/jobs/{job.id}", None),
        ):
            with self.subTest(f"{method} {path}"):
                response = self.client.request(method, path, headers=noah_headers, json=body)
                self.assertEqual(response.status_code, 404, response.text)

        # Admins, and the UI server without sign-in, see every job of the tenant.
        self.assertEqual(self._listed(ada_headers), [job.id])
        self.assertEqual(self._listed({"X-WoTBot-Tenant": "alpha"}), [job.id])

        response = self.client.delete(f"/jobs/{job.id}", headers=mia_headers)
        self.assertEqual(response.status_code, 200, response.text)

    async def test_job_events_only_reach_people_who_may_see_the_job(self) -> None:
        mia, mia_headers = self._user("mia@example.org")
        noah, _ = self._user("noah@example.org")
        mine, theirs = await self._job_of(mia), await self._job_of(noah)

        async def events(*, last_event_id=None):
            for index, job in enumerate((mine, theirs)):
                yield f"{index}-0", {"job": job.model_dump(mode="json"), "tenant_id": "alpha"}

        self.service.subscribe_run_events = events
        response = self.client.get("/jobs/events", headers=mia_headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn(mine.id, response.text)
        self.assertNotIn(theirs.id, response.text)

    async def test_job_stream_rechecks_a_demotion_then_deactivation(self) -> None:
        admin, headers = self._user("ada@example.org", "admin")
        member, _ = self._user("mia@example.org")
        other = await self._job_of(member)
        own = await self._job_of(admin)

        async def events(*, last_event_id=None):
            def event(job, marker):
                return {"tenant_id": "alpha", "job": job.model_dump(mode="json"), "value": marker}

            yield "1-0", event(other, "before-demotion")
            with tenant_scope("alpha"), self.sessions.begin() as session:
                get_account(session, admin.user_id).role = "member"
            yield "2-0", event(other, "private-result")
            yield "3-0", event(own, "own-result")
            with tenant_scope("alpha"), self.sessions.begin() as session:
                get_account(session, admin.user_id).is_active = False
            yield "4-0", event(own, "after-deactivation")

        self.service.subscribe_run_events = events
        response = self.client.get("/jobs/events", headers=headers)
        self.assertIn("before-demotion", response.text)
        self.assertNotIn("private-result", response.text)
        self.assertIn("own-result", response.text)
        self.assertNotIn("after-deactivation", response.text)

    async def test_job_routes_preserve_policy_denials(self) -> None:
        _, headers = self._user("mia@example.org")
        for method, url, operation, body in (
            ("POST", "/jobs", "create_job", _REQUEST.model_dump(mode="json")),
            ("PATCH", "/jobs/j", "update_job", {"enabled": True}),
            ("POST", "/jobs/j/run", "trigger_job_now", None),
            ("POST", "/jobs/j/reply", "reply_to_job", {"message": "answer"}),
        ):
            with (
                self.subTest(operation),
                patch.object(self.service, operation, side_effect=HTTPException(403, "disabled")),
            ):
                answer = self._request(method, url, headers, body, status=403)
                self.assertEqual(answer["detail"], "disabled")

    async def test_a_job_acts_for_its_owner_with_their_current_rights(self) -> None:
        mia, _ = self._user("mia@example.org")
        job = await self._job_of(mia)
        seen: list[Actor | None] = []

        async def run(job, *, run, trigger):
            seen.append(current_actor())
            return {"ok": True, "assistant": "All lamps fine"}

        agent_runner = Mock(run=AsyncMock(side_effect=run))
        executor = JobExecutor(
            Settings(), repo=self.store, agent_runner=agent_runner, event_publisher=_Publisher()
        )

        result = await executor.run_job(job.id, {"source": "manual"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(seen, [mia])

        # Once the owner is deactivated the job no longer runs, and says why.
        with tenant_scope("alpha"), self.sessions() as session:
            get_account(session, mia.user_id).is_active = False
            session.commit()
        result = await executor.run_job(job.id, {"source": "manual"})
        self.assertEqual(result["error"], "The job did not run: " + OWNER_GONE)
        self.assertEqual(len(seen), 1)
        with tenant_scope("alpha"):
            runs = await self.store.list_job_runs(job.id)
        self.assertEqual(
            [run.error for run in runs if run.error], ["The job did not run: " + OWNER_GONE]
        )

    async def test_event_jobs_stop_when_their_owner_loses_sight_of_the_thing(self) -> None:
        mia, _ = self._user("mia@example.org")
        with tenant_scope("alpha"), self.sessions() as session:
            create_thing(
                session,
                {
                    "@context": "https://www.w3.org/2022/wot/td/v1.1",
                    "id": "urn:alpha:door",
                    "title": "Door",
                    "securityDefinitions": {"nosec_sc": {"scheme": "nosec"}},
                    "security": "nosec_sc",
                },
            )
            replace_shares(session, "urn:alpha:door", [Share(mia.user_id, "view")], created_by=None)
            session.commit()
        request = _REQUEST.model_copy(
            update={"trigger": EventTrigger(thing_id="urn:alpha:door", event_name="opened")}
        )
        with tenant_scope("alpha"), actor_scope(mia):
            job = await self.store.create_job(request, next_run_at=None, subscription_id="s-1")
        agent_runner = Mock(run=AsyncMock(return_value={"ok": True, "assistant": "Door opened"}))
        executor = JobExecutor(
            Settings(), repo=self.store, agent_runner=agent_runner, event_publisher=_Publisher()
        )
        event = {"source": "event", "data": {"opened_by": "someone"}}

        self.assertTrue((await executor.run_job(job.id, event))["ok"])
        # The event's data no longer reaches Mia once the door is unshared.
        with tenant_scope("alpha"), self.sessions() as session:
            replace_shares(session, "urn:alpha:door", [], created_by=None)
            session.commit()
        event["data"] = {"opened_by": "private-value"}
        result = await executor.run_job(job.id, event)
        self.assertIn("can no longer see the Thing 'urn:alpha:door'", result["error"])
        self.assertEqual(agent_runner.run.await_count, 1)
        with tenant_scope("alpha"):
            await self.store.disable_job(job.id)
        skipped = await executor.run_job(job.id, event)
        with tenant_scope("alpha"):
            runs = await self.store.list_job_runs(job.id)
            events = await self.store.list_job_run_events(job.id)
        self.assertEqual(len(runs), 3)
        self.assertNotIn("private-value", repr((result, skipped, runs, events)))

    async def test_event_job_requires_read_scope_even_with_a_tenant_share(self) -> None:
        runtime = self._event_jobs()
        with self.sessions() as session:
            key, _ = create_api_key(
                session,
                user_id="automation",
                name="limited",
                scopes=["agent:invoke"],
                tenant_id="alpha",
            )
        owner = Actor(scopes=frozenset({"agent:invoke"}), api_key_id=key.id)
        request = CreateJobRequest(name="Watch", **_watching("door"))
        with tenant_scope("alpha"):
            with self.sessions.begin() as session:
                replace_shares(session, "urn:alpha:door", [Share(None, "view")], created_by=None)
            with actor_scope(owner):
                with self.assertRaises(HTTPException) as denied:
                    await self.client.app.state.service.create_job(request)
                self.assertEqual(denied.exception.status_code, 403)
                await self.client.app.state.service.create_job(_REQUEST)
                job = await self.store.create_job(
                    request, next_run_at=None, subscription_id="legacy"
                )
            executor = JobExecutor(
                Settings(), repo=self.store, agent_runner=AsyncMock(), event_publisher=_Publisher()
            )
            result = await executor.run_job(job.id, {"source": "event", "data": "private-value"})
            self.assertIn("things:read", result["error"])
            self.assertNotIn("private-value", repr(await self.store.list_job_runs(job.id)))
        self.assertEqual(runtime.active, {})

    async def test_event_jobs_resubscribe_in_their_tenant_for_their_owner_after_a_restart(
        self,
    ) -> None:
        mia, _ = self._user("mia@example.org")
        with tenant_scope("alpha"), self.sessions() as session:
            create_thing(
                session,
                {
                    "@context": "https://www.w3.org/2022/wot/td/v1.1",
                    "id": "urn:alpha:door",
                    "title": "Door",
                    "securityDefinitions": {"nosec_sc": {"scheme": "nosec"}},
                    "security": "nosec_sc",
                },
            )
            replace_shares(session, "urn:alpha:door", [Share(mia.user_id, "view")], created_by=None)
            session.commit()
        request = _REQUEST.model_copy(
            update={"trigger": EventTrigger(thing_id="urn:alpha:door", event_name="opened")}
        )
        with tenant_scope("alpha"), actor_scope(mia):
            job = await self.store.create_job(request, next_run_at=None, subscription_id="s-old")
        runtime = WotRuntimeClient(Settings())
        reconciler = EventSubscriptionReconciler(repo=self.store, runtime_client=runtime)
        answer = {"subscription": {"subscriptionId": "s-new"}}

        # The worker runs for nobody in no tenant; each job subscribes in its own.
        with patch.object(WotRuntimeClient, "_request", AsyncMock(return_value=answer)):
            self.assertEqual(await reconciler.sync(), 1)
        with tenant_scope("alpha"), actor_scope(mia):
            resubscribed = await self.store.get_job(job.id)
        self.assertEqual(resubscribed.subscription_id, "s-new")

        # A Thing the owner may no longer see is not subscribed to again.
        with tenant_scope("alpha"), self.sessions() as session:
            replace_shares(session, "urn:alpha:door", [], created_by=None)
            session.commit()
        with patch.object(WotRuntimeClient, "_request", AsyncMock(return_value=answer)) as calls:
            self.assertEqual(await reconciler.sync(), 0)
        self.assertEqual(calls.await_count, 1)  # removing the old subscription only

    def _event_jobs(self) -> _Runtime:
        """Serve event jobs on Alpha's door and gate against a fake runtime."""
        with tenant_scope("alpha"), self.sessions() as session:
            for name in ("door", "gate"):
                create_thing(
                    session,
                    {
                        "@context": "https://www.w3.org/2022/wot/td/v1.1",
                        "id": f"urn:alpha:{name}",
                        "title": name,
                        "securityDefinitions": {"nosec_sc": {"scheme": "nosec"}},
                        "security": "nosec_sc",
                    },
                )
            session.commit()
        runtime = _Runtime()
        mocked = patch.object(WotRuntimeClient, "_request", AsyncMock(side_effect=runtime.request))
        mocked.start()
        self.addCleanup(mocked.stop)
        self.client.app.state.service = JobService(
            Settings(),
            repo=self.store,
            runtime_client=WotRuntimeClient(Settings()),
            schedule_manager=AsyncMock(),
            record_store=Mock(),
        )
        return runtime

    def _share(self, thing_id: str, *actors: Actor) -> None:
        with tenant_scope("alpha"), self.sessions() as session:
            shares = [Share(actor.user_id, "view") for actor in actors]
            replace_shares(session, thing_id, shares, created_by=None)
            session.commit()

    def _request(self, method: str, path: str, headers, body=None, *, status: int = 200) -> dict:
        response = self.client.request(method, path, headers=headers, json=body)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def _watch(self, headers, thing: str = "door") -> dict:
        return self._request("POST", "/jobs", headers, _watching(thing) | {"name": "Watch"})

    async def test_an_event_job_waits_while_its_owner_is_paused(self) -> None:
        runtime = self._event_jobs()
        mia, headers = self._user("mia@example.org")
        self._share("urn:alpha:door", mia)
        job = self._watch(headers)
        self.assertEqual(len(runtime.active), 1)

        def confirmed(days_ago: int) -> None:
            with tenant_scope("alpha"), self.sessions() as session:
                account = get_account(session, mia.user_id)
                account.joined_automatically = True
                account.login_confirmed_at = utc_now() - timedelta(days=days_ago)
                session.commit()

        confirmed(31)
        # WoTBot restarts meanwhile: the job is kept, but listens to nothing.
        service = self.client.app.state.service
        await service.reconcile_tenant("alpha")
        self.assertEqual(runtime.active, {})
        waiting = self._request("GET", f"/jobs/{job['id']}", headers)
        self.assertTrue(waiting["enabled"])
        self.assertIn(OWNER_PAUSED, json.dumps(waiting["resource_health"]))

        confirmed(0)
        await service.reconcile_tenant("alpha")
        self.assertEqual(len(runtime.active), 1)
        running = self._request("GET", f"/jobs/{job['id']}", headers)
        self.assertNotIn(OWNER_PAUSED, json.dumps(running["resource_health"]))

    async def test_admins_stop_and_restart_the_subscription_of_a_members_job(self) -> None:
        runtime = self._event_jobs()
        mia, mia_headers = self._user("mia@example.org")
        _, ada_headers = self._user("ada@example.org", "admin")
        self._share("urn:alpha:door", mia)
        self._share("urn:alpha:gate", mia)
        as_mia = f"user:alpha:{mia.user_id}"
        door = (as_mia, "urn:wotbot:thing:alpha:urn:alpha:door", "opened")
        gate = (as_mia, "urn:wotbot:thing:alpha:urn:alpha:gate", "opened")
        job = self._watch(mia_headers)
        path = f"/jobs/{job['id']}"
        self.assertEqual(list(runtime.active.values()), [door])

        self._request("PATCH", path, ada_headers, {"enabled": False})
        self.assertEqual(runtime.active, {})
        # Enabled again it still runs for Mia, so it subscribes for her too.
        resumed = self._request("PATCH", path, ada_headers, {"enabled": True})
        self.assertEqual(runtime.active, {resumed["subscription_id"]: door})

        moved = self._request("PATCH", path, ada_headers, {"definition": _watching("gate")})
        self.assertEqual(runtime.active, {moved["subscription_id"]: gate})
        # Mia can therefore still stop it herself, and so can Ada.
        self._request("PATCH", path, mia_headers, {"enabled": False})
        self.assertEqual(runtime.active, {})
        self._request("PATCH", path, mia_headers, {"enabled": True})
        self._request("DELETE", path, ada_headers)
        self.assertEqual(runtime.active, {})

    async def test_admins_cannot_subscribe_a_job_to_what_its_owner_may_not_see(self) -> None:
        runtime = self._event_jobs()
        mia, mia_headers = self._user("mia@example.org")
        _, ada_headers = self._user("ada@example.org", "admin")
        self._share("urn:alpha:door", mia)
        job = self._watch(mia_headers)
        path = f"/jobs/{job['id']}"
        before = dict(runtime.active)

        body = {"definition": _watching("gate")}
        refused = self._request("PATCH", path, ada_headers, body, status=502)
        self.assertIn("'urn:alpha:gate' was not found", refused["detail"])
        self.assertEqual(runtime.active, before)
        unchanged = self._request("GET", path, ada_headers)
        self.assertEqual(unchanged["trigger"]["thing_id"], "urn:alpha:door")

        self._request("PATCH", path, ada_headers, {"enabled": False})
        self._request(
            "PATCH", path, ada_headers, {**body, "enabled": True, "name": "Moved"}, status=502
        )
        paused = self._request("GET", path, ada_headers)
        self.assertFalse(paused["enabled"])
        self.assertEqual(paused["name"], "Watch")
        self.assertIsNone(paused["subscription_id"])
        with tenant_scope("alpha"), self.sessions() as session:
            get_account(session, mia.user_id).is_active = False
            session.commit()
        answer = self._request("PATCH", path, ada_headers, {"enabled": True}, status=400)
        self.assertIn("owner was deactivated", answer["detail"])
        self.assertEqual(runtime.active, {})
        self.assertFalse(self._request("GET", path, ada_headers)["enabled"])

    async def test_a_subscription_stays_while_another_job_uses_it(self) -> None:
        runtime = self._event_jobs()
        mia, mia_headers = self._user("mia@example.org")
        self._share("urn:alpha:door", mia)
        first, second = self._watch(mia_headers), self._watch(mia_headers)
        self.assertEqual(first["subscription_id"], second["subscription_id"])

        self._request("DELETE", f"/jobs/{first['id']}", mia_headers)
        self.assertEqual(list(runtime.active), [second["subscription_id"]])
        # Neither does an edit that cannot be stored stop the job being edited.
        with patch.object(JobStore, "replace_job_definition", side_effect=RuntimeError("db down")):
            self._request(
                "PATCH",
                f"/jobs/{second['id']}",
                mia_headers,
                {"definition": _watching("door")},
                status=502,
            )
        self.assertEqual(list(runtime.active), [second["subscription_id"]])
        self._request("PATCH", f"/jobs/{second['id']}", mia_headers, {"enabled": False})
        self.assertEqual(runtime.active, {})

    async def test_jobs_created_through_a_key_act_with_its_scopes_until_revoked(self) -> None:
        with self.sessions() as session:
            key, _ = create_api_key(
                session,
                user_id="integration",
                name="integration",
                scopes=["agent:invoke", "things:read"],
                tenant_id="alpha",
            )
        job = await self._job_of(
            Actor(scopes=frozenset({"agent:invoke", "things:read"}), api_key_id=key.id)
        )
        self.assertEqual((job.owner_user_id, job.owner_api_key_id), (None, key.id))
        seen: list[Actor | None] = []

        async def run(job, *, run, trigger):
            seen.append(current_actor())
            return {"ok": True, "assistant": "done"}

        executor = JobExecutor(
            Settings(),
            repo=self.store,
            agent_runner=Mock(run=AsyncMock(side_effect=run)),
            event_publisher=_Publisher(),
        )
        await executor.run_job(job.id, {"source": "manual"})
        self.assertEqual(seen[0].scopes, {"agent:invoke", "things:read"})
        self.assertEqual(seen[0].api_key_id, key.id)

        with self.sessions() as session:
            session.get(ApiKey, key.id).is_active = False
            session.commit()
        result = await executor.run_job(job.id, {"source": "manual"})
        self.assertEqual(result["error"], "The job did not run: " + OWNER_GONE)

    async def test_admins_take_over_a_paused_job_of_a_key(self) -> None:
        runtime = self._event_jobs()
        self.client.app.include_router(tenants_router)
        mia, mia_headers = self._user("mia@example.org")
        ada, ada_headers = self._user("ada@example.org", "admin")
        with self.sessions() as session:
            key, _ = create_api_key(
                session,
                "integration",
                "integration",
                ["agent:invoke", "things:read", "things:write"],
                tenant_id="alpha",
            )
        self._share("urn:alpha:door", mia)
        request = CreateJobRequest(name="Watch", **_watching("door"))
        with (
            tenant_scope("alpha"),
            actor_scope(Actor(scopes=frozenset(key.scopes), api_key_id=key.id)),
        ):
            job = await self.client.app.state.service.create_job(request)
        path, take = f"/jobs/{job.id}", f"/api/tenant/jobs/{job.id}/reassign"
        self.assertEqual(
            [namespace for namespace, *_ in runtime.active.values()], [f"key:alpha:{key.id}"]
        )

        self._request("POST", take, mia_headers, {}, status=403)
        # While it is enabled, its subscription belongs to the key.
        self.assertIn("Pause", self._request("POST", take, ada_headers, {}, status=409)["detail"])
        self._request("PATCH", path, ada_headers, {"enabled": False})
        self._request("POST", take, ada_headers, {})

        taken = self._request("GET", path, ada_headers)
        self.assertEqual(
            (taken["owner_user_id"], taken["owner_api_key_id"], taken["enabled"]),
            (ada.user_id, None, False),
        )
        self._request("PATCH", path, ada_headers, {"enabled": True})
        self.assertEqual(
            [namespace for namespace, *_ in runtime.active.values()], [f"user:alpha:{ada.user_id}"]
        )
        # People's jobs stay theirs.
        theirs = self._watch(mia_headers)
        self._request("PATCH", f"/jobs/{theirs['id']}", mia_headers, {"enabled": False})
        self._request(
            "POST", f"/api/tenant/jobs/{theirs['id']}/reassign", ada_headers, {}, status=409
        )

    async def test_jobs_cannot_be_created_on_nobodys_behalf(self) -> None:
        with patch.object(actor_module, "_unbound", None):
            with tenant_scope("alpha"), self.assertRaises(PermissionError):
                await self.store.create_job(_REQUEST, next_run_at=None, subscription_id=None)
