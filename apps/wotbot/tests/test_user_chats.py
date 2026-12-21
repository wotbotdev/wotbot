"""Signed-in users reach the UI-facing routes, and chats are private to them."""

from __future__ import annotations

import os
import unittest
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, MessagesState, StateGraph

from tests.tenant_helpers import reset_tenants
from wotbot.auth.actor import OPERATOR, Actor, current_actor
from wotbot.auth.dependencies import ui_caller
from wotbot.core.config import get_settings
from wotbot.core.config_router import router as config_router
from wotbot.core.scopes import ROLE_SCOPES
from wotbot.core.database import (
    get_connection_pool,
    get_session_factory,
    get_sqlalchemy_engine,
    init_db,
)
from wotbot.jobs.routes import router as jobs_router
from wotbot.media.routes import create_media_router
from wotbot.tenants import tenant_scope
from wotbot.tenants.store import create_tenant
from wotbot.threads.routes import create_threads_router
from wotbot.users.store import create_session, create_user, delete_session

pytestmark = pytest.mark.skipif(
    not os.getenv("WOTBOT_TEST_DATABASE_URL"),
    reason="WOTBOT_TEST_DATABASE_URL is required for Postgres chat tests",
)


def _close_cached_handles() -> None:
    if get_connection_pool.cache_info().currsize:
        get_connection_pool().close()
    get_connection_pool.cache_clear()
    get_session_factory.cache_clear()
    if get_sqlalchemy_engine.cache_info().currsize:
        get_sqlalchemy_engine().dispose()
    get_sqlalchemy_engine.cache_clear()


class UserChatsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._saved_url = os.environ.get("REGISTRY_DATABASE_URL")
        self._saved_admins = os.environ.get("PLATFORM_ADMIN_EMAILS")
        os.environ["REGISTRY_DATABASE_URL"] = os.environ["WOTBOT_TEST_DATABASE_URL"]
        # Platform admins count as such only while listed here.
        os.environ["PLATFORM_ADMIN_EMAILS"] = "root@example.org"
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

        app = FastAPI()
        app.include_router(
            create_threads_router(
                get_checkpointer=lambda: None,
                authorize=ui_caller("agent:invoke"),
                get_graph=lambda: None,
                get_settings=lambda: None,
            )
        )
        app.include_router(
            create_media_router(get_settings=lambda: None, authorize=ui_caller("agent:invoke"))
        )
        app.include_router(jobs_router)
        app.include_router(config_router)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        _close_cached_handles()
        if self._saved_url is None:
            os.environ.pop("REGISTRY_DATABASE_URL", None)
        else:
            os.environ["REGISTRY_DATABASE_URL"] = self._saved_url
        if self._saved_admins is None:
            os.environ.pop("PLATFORM_ADMIN_EMAILS", None)
        else:
            os.environ["PLATFORM_ADMIN_EMAILS"] = self._saved_admins
        get_settings.cache_clear()

    def _signed_in(self, tenant_id: str, email: str, role: str = "member") -> dict[str, str]:
        with tenant_scope(tenant_id), self.sessions() as session:
            account = create_user(session, email=email, role=role)
            token, _ = create_session(session, account.id, ttl=timedelta(hours=1))
            session.commit()
        return {"Authorization": f"Bearer {token}"}

    def _thread_ids(self, headers: dict[str, str]) -> list[str]:
        response = self.client.get("/threads", headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        return [thread["id"] for thread in response.json()]

    def test_chats_are_private_to_the_user_who_started_them(self) -> None:
        mia = self._signed_in("alpha", "mia@example.org")
        noah = self._signed_in("alpha", "noah@example.org")
        created = self.client.post("/threads", headers=mia, json={})
        self.assertEqual(created.status_code, 200, created.text)
        thread_id = created.json()["id"]

        self.assertEqual(self._thread_ids(mia), [thread_id])
        self.assertEqual(self._thread_ids(noah), [])
        for method, path, body in (
            ("GET", f"/threads/{thread_id}", None),
            ("GET", f"/threads/{thread_id}/state", None),
            ("PATCH", f"/threads/{thread_id}", {"title": "Mine now"}),
            ("POST", f"/threads/{thread_id}/runs/stream", {}),
            ("POST", f"/threads/{thread_id}/runs/cancel", None),
            ("DELETE", f"/threads/{thread_id}", None),
            ("POST", "/threads", {"id": thread_id}),
            ("POST", "/media/livekit/token", {"threadId": thread_id}),
        ):
            with self.subTest(f"{method} {path}"):
                response = self.client.request(method, path, headers=noah, json=body)
                self.assertEqual(response.status_code, 404, response.text)

        # The UI server acting without sign-in still sees every chat of a tenant.
        self.assertEqual(self._thread_ids({"X-WoTBot-Tenant": "alpha"}), [thread_id])

    def test_no_login_switching_tenant_invalidates_every_old_thread_route(self):
        alpha = {"X-WoTBot-Tenant": "alpha"}
        beta = {"X-WoTBot-Tenant": "beta"}
        tid = self.client.post("/threads", headers=alpha, json={}).json()["id"]
        for method, path, body in (
            ("GET", f"/threads/{tid}", None),
            ("GET", f"/threads/{tid}/state", None),
            ("PATCH", f"/threads/{tid}", {"title": "Other tenant"}),
            ("POST", f"/threads/{tid}/runs/stream", {}),
            ("POST", f"/threads/{tid}/runs/fork", {"message_id": "old"}),
            ("POST", f"/threads/{tid}/runs/cancel", None),
            ("POST", "/threads", {"id": tid}),
            ("POST", "/media/livekit/token", {"threadId": tid}),
            ("POST", "/media/livekit/dispatch", {"threadId": tid}),
            ("DELETE", f"/threads/{tid}", None),
        ):
            with self.subTest(method=method, path=path):
                response = self.client.request(method, path, headers=beta, json=body)
                self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(self._thread_ids(alpha), [tid])
        self.assertEqual(self._thread_ids(beta), [])
        from wotbot.threads.store import ThreadOwnershipError, ThreadStore

        with tenant_scope("beta"), self.assertRaises(ThreadOwnershipError):
            ThreadStore().create(thread_id=tid)

    def test_the_agent_acts_with_the_rights_of_the_signed_in_user(self) -> None:
        seen: list[Actor | None] = []

        async def respond(state: MessagesState) -> dict:
            seen.append(current_actor())
            return {"messages": [AIMessage(content="ok")]}

        builder = StateGraph(MessagesState)
        builder.add_node("respond", respond)
        builder.add_edge(START, "respond")
        graph = builder.compile(checkpointer=InMemorySaver())
        app = FastAPI()
        app.include_router(
            create_threads_router(
                get_checkpointer=lambda: None,
                authorize=ui_caller("agent:invoke"),
                get_graph=lambda: graph,
                get_settings=lambda: None,
            )
        )
        client = TestClient(app)

        for headers, scopes in (
            (self._signed_in("alpha", "mia@example.org"), ROLE_SCOPES["member"]),
            (self._signed_in("alpha", "ada@example.org", "admin"), ROLE_SCOPES["admin"]),
            ({"X-WoTBot-Tenant": "alpha"}, OPERATOR.scopes),
        ):
            thread_id = client.post("/threads", headers=headers, json={}).json()["id"]
            response = client.post(
                f"/threads/{thread_id}/runs/stream",
                headers=headers,
                json={"input": {"messages": [{"type": "human", "content": "hi"}]}},
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(seen[-1].scopes, frozenset(scopes))

    def test_chats_stay_in_their_tenant(self) -> None:
        root = self._signed_in("default", "root@example.org", "platform_admin")
        in_beta = {**root, "X-WoTBot-Tenant": "beta"}
        for headers in (root, in_beta):
            self.assertEqual(
                self.client.post("/threads", headers=headers, json={}).status_code, 403
            )

        member = self._signed_in("alpha", "mia@example.org")
        picked = self.client.get("/threads", headers={**member, "X-WoTBot-Tenant": "beta"})
        self.assertEqual(picked.status_code, 403)

    def test_ended_sessions_are_refused(self) -> None:
        mia = self._signed_in("alpha", "mia@example.org")
        with self.sessions() as session:
            delete_session(session, mia["Authorization"][7:])
            session.commit()
        self.assertEqual(self.client.get("/threads", headers=mia).status_code, 401)

    def test_the_configuration_report_needs_platform_rights(self) -> None:
        admin = self._signed_in("alpha", "ada@example.org", "admin")
        self.assertEqual(self.client.get("/api/config", headers=admin).status_code, 403)
