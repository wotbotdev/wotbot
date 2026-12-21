"""What happens to sessions, API keys and jobs of people who leave."""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import httpx
from fastapi import Request
from sqlalchemy import select, update

from tests.test_login import pytestmark  # noqa: F401  (skips without a test database)
from tests.test_login_groups import LoginGroupsCase
from wotbot.api_keys.router import router as keys_router
from wotbot.api_keys.store import create_api_key
from wotbot.auth.dependencies import stream_guard
from wotbot.auth.providers import credentials_still_valid
from wotbot.core.time import utc_now
from wotbot.jobs.access import OWNER_GONE, OWNER_PAUSED, job_actor, why_nobody
from wotbot.jobs.db import JobRecord
from wotbot.tenants import all_tenants_scope, tenant_scope
from wotbot.tenants.models import Tenant
from wotbot.users.models import UserAccount, UserSession
from wotbot.users.sealing import SealError, unseal
from wotbot.users.store import hash_session_token

UNREACHABLE = httpx.Response(503)


class SessionChecksCase(LoginGroupsCase):
    def setUp(self) -> None:
        super().setUp()
        self.provider.refreshable = True

    def _token(self, who: str, *groups: str, **claims: Any) -> str:
        response = self._arrive(who, *groups, **claims)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["session_token"]

    def _status(self, token: str) -> int:
        headers = {"Authorization": f"Bearer {token}"}
        return self.client.get("/api/me", headers=headers).status_code

    def _later(self, **by: float) -> None:
        """Let time pass for every session."""
        passed = timedelta(**by)
        with self.sessions() as session:
            session.execute(
                update(UserSession)
                .where(UserSession.refresh_token.is_not(None))
                .values(
                    checked_at=UserSession.checked_at - passed,
                    next_check_at=UserSession.next_check_at - passed,
                )
            )
            session.commit()

    def _stored(self, token: str) -> UserSession | None:
        with self.sessions() as session:
            return session.scalar(
                select(UserSession).where(UserSession.token_hash == hash_session_token(token))
            )

    def _account(self, email: str) -> UserAccount:
        with all_tenants_scope(), self.sessions() as session:
            return session.scalars(select(UserAccount).where(UserAccount.email == email)).one()


class SessionChecksTestCase(SessionChecksCase):
    def test_the_provider_is_asked_every_ten_minutes(self) -> None:
        self._invite("alpha", "mia@example.org")
        token = self._token("mia")
        self._later(minutes=9)
        self.assertEqual(self._status(token), 200)
        self.assertEqual(self.provider.refreshes, 0)
        for asked in (1, 2, 3):  # each time with the token from the last answer
            self._later(minutes=11)
            self.assertEqual([self._status(token) for _ in range(3)], [200] * 3)
            self.assertEqual(self.provider.refreshes, asked)

    def test_a_refused_login_ends_only_this_session(self) -> None:
        self._rule({"group": "/region"})
        here, there = self._token("vroni", "/region"), self._token("vroni", "/region")
        stored = self._stored(here)
        assert stored is not None
        sealed = unseal(stored.refresh_token or b"", session_token=here, session_id=stored.id)
        del self.provider.refresh_tokens[sealed]
        self._later(minutes=11)
        self.assertEqual((self._status(here), self._status(there)), (401, 200))
        self.assertIsNone(self._stored(here))
        # It may just have been idle for too long, so nothing else of theirs stops.
        self.assertFalse(self._account("vroni@example.org").is_paused)

    def test_who_no_longer_meets_the_rule_is_out_everywhere(self) -> None:
        self._rule({"group": "/region"})
        self._group("Lakeside", "/lakeside")
        here, there = (self._token("vroni", "/region", "/lakeside") for _ in range(2))
        user_id = self._account("vroni@example.org").id
        self.provider.people["vroni"] = {"groups": ["/lakeside"]}
        self._later(minutes=11)
        self.assertEqual((self._status(here), self._status(there)), (401, 401))
        self.assertEqual(self._in_groups(user_id), set())
        self.assertTrue(self._account("vroni@example.org").is_paused)

    def test_groups_follow_the_login_during_a_session(self) -> None:
        self._invite("alpha", "mia@example.org")
        old, new = self._group("Lakeside", "/lakeside"), self._group("Riverside", "/riverside")
        token = self._token("mia", "/lakeside")
        user_id = self._account("mia@example.org").id
        self.assertEqual(self._in_groups(user_id), {old})
        self.provider.people["mia"] = {"groups": ["/riverside"]}
        self._later(minutes=11)
        self.assertEqual(self._status(token), 200)
        self.assertEqual(self._in_groups(user_id), {new})

    def test_invited_people_need_not_meet_the_rule(self) -> None:
        self._rule({"group": "/region"})
        self._invite("alpha", "mia@example.org")
        token = self._token("mia")
        self._later(minutes=11)
        self.assertEqual(self._status(token), 200)

    def test_an_outage_is_bridged_for_an_hour(self) -> None:
        self._invite("alpha", "mia@example.org")
        token = self._token("mia")
        answers = {
            "unreachable": httpx.Response(503),
            "misconfigured": httpx.Response(401, json={"error": "invalid_client"}),
            "nonsense": httpx.Response(200, text="<html>"),
        }
        for case, answer in answers.items():
            with self.subTest(case):
                asked = self.provider.refreshes
                self.provider.on_refresh = lambda answer=answer: answer
                self._later(minutes=11)
                self.assertEqual([self._status(token) for _ in range(3)], [200] * 3)
                self.assertEqual(self.provider.refreshes, asked + 1)  # not on every request
        self._later(minutes=40)
        self.assertEqual([self._status(token) for _ in range(2)], [401] * 2)
        self.assertFalse(self._still_streams(token))
        # The session was not thrown away: it goes on when the provider is back.
        self.provider.on_refresh = lambda: None
        self._later(minutes=2)
        self.assertEqual(self._status(token), 200)
        self.assertTrue(self._still_streams(token))

    def test_without_refresh_tokens_sessions_last_as_before(self) -> None:
        self.provider.refreshable = False
        self._invite("alpha", "mia@example.org")
        token = self._token("mia")
        self._later(hours=11)
        self.assertEqual(self._status(token), 200)
        self.assertEqual(self.provider.refreshes, 0)

    def test_an_answer_without_an_id_token_keeps_what_is_known(self) -> None:
        self._rule({"group": "/region"})
        group = self._group("Lakeside", "/lakeside")
        token = self._token("vroni", "/region", "/lakeside")
        confirmed = self._account("vroni@example.org").login_confirmed_at
        self.provider.on_refresh = lambda: httpx.Response(200, json={"access_token": "x"})
        for _ in range(2):  # the same refresh token stays in use
            self._later(minutes=11)
            self.assertEqual(self._status(token), 200)
        account = self._account("vroni@example.org")
        self.assertEqual(self._in_groups(account.id), {group})
        self.assertEqual(account.login_confirmed_at, confirmed)  # says nothing about the rule

    def test_an_unacceptable_id_token_ends_the_session(self) -> None:
        from cryptography.hazmat.primitives.asymmetric import rsa

        self._invite("alpha", "mia@example.org")
        self._invite("alpha", "ada@example.org", "admin")
        other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        for case, person, signing in (
            ("someone else", {"sub": "ada"}, {}),
            ("another issuer", {"iss": "https://evil.example.org"}, {}),
            ("another client", {"aud": "other"}, {}),
            ("a forged signature", {}, {"key": other_key}),
        ):
            with self.subTest(case):
                self.provider.people, self.provider.signing = {}, {}
                token = self._token("mia")
                self.provider.people["mia"], self.provider.signing = person, signing
                self._later(minutes=11)
                self.assertEqual(self._status(token), 401)
                self.assertIsNone(self._stored(token))

    def test_platform_admins_are_checked_too(self) -> None:
        self.destination = {"context": "platform"}
        token = self._token("root")
        self._later(minutes=11)
        self.assertEqual((self._status(token), self.provider.refreshes), (200, 1))
        self.provider.refresh_tokens.clear()
        self._later(minutes=11)
        self.assertEqual(self._status(token), 401)

    def test_a_deactivated_account_does_not_come_back(self) -> None:
        user_id = self._invite("alpha", "mia@example.org")
        token = self._token("mia")

        def deactivate() -> None:
            with tenant_scope("alpha"), self.sessions() as session:
                session.execute(
                    update(UserAccount).where(UserAccount.id == user_id).values(is_active=False)
                )
                session.commit()

        self.provider.on_refresh = deactivate  # while the provider is being asked
        self._later(minutes=11)
        self.assertEqual(self._status(token), 401)
        self.assertIsNone(self._stored(token))

    def test_requests_at_the_same_time_ask_once(self) -> None:
        self._invite("alpha", "mia@example.org")
        token = self._token("mia")
        for case, away in (("at work", {"minutes": 11}), ("back after lunch", {"hours": 2})):
            with self.subTest(case):
                asked, release = self.provider.refreshes, threading.Event()
                self.provider.on_refresh = lambda release=release: release.wait(5) and None
                self._later(**away)
                with ThreadPoolExecutor(8) as pool:
                    answers = [pool.submit(self._status, token) for _ in range(8)]
                    if case == "at work":  # the others do not wait for the answer
                        done = 0
                        while done < 7:
                            done = sum(answer.done() for answer in answers)
                    release.set()
                    self.assertEqual([answer.result() for answer in answers], [200] * 8)
                self.assertEqual(self.provider.refreshes, asked + 1)

    def test_a_claim_left_by_a_crash_expires(self) -> None:
        self._invite("alpha", "mia@example.org")
        token = self._token("mia")
        self._later(minutes=11)
        with self.sessions() as session:
            session.execute(
                update(UserSession).values(checking_until=utc_now() + timedelta(milliseconds=300))
            )
            session.commit()
        self.assertEqual((self._status(token), self.provider.refreshes), (200, 0))
        threading.Event().wait(0.4)
        self.assertEqual((self._status(token), self.provider.refreshes), (200, 1))

    def test_the_database_alone_does_not_reveal_refresh_tokens(self) -> None:
        self._invite("alpha", "mia@example.org")
        token, other = self._token("mia"), self._token("mia")
        (secret, _), stored = self.provider.refresh_tokens, self._stored(token)
        assert stored is not None and stored.refresh_token is not None
        self.assertNotIn(secret.encode(), stored.refresh_token)
        self.assertEqual(
            unseal(stored.refresh_token, session_token=token, session_id=stored.id), secret
        )
        for case, key, session_id in (
            ("the hash in the database", stored.token_hash, stored.id),
            ("another session's token", other, stored.id),
            ("moved to another session", token, "other"),
        ):
            with self.subTest(case), self.assertRaises(SealError):
                unseal(stored.refresh_token, session_token=key, session_id=session_id)

    def _still_streams(self, token: str) -> bool:
        return credentials_still_valid(self._request(token))

    def _request(self, token: str) -> Request:
        headers = [(b"authorization", f"Bearer {token}".encode()), (b"host", b"x")]
        scope = {"type": "http", "method": "GET", "path": "/api/jobs/events", "headers": headers}
        app = SimpleNamespace(state=SimpleNamespace())
        return Request({**scope, "query_string": b"", "app": app, "client": None})

    def test_open_streams_end_with_the_session(self) -> None:
        self._invite("alpha", "mia@example.org")
        token = self._token("mia")
        allowed = stream_guard(self._request(token), every=0)
        self.assertTrue(asyncio.run(allowed()))
        self._later(minutes=11)
        self.assertTrue(asyncio.run(allowed()))
        self.assertEqual(self.provider.refreshes, 0)  # a stream is not someone working
        self.client.post("/api/auth/logout", headers={"Authorization": f"Bearer {token}"})
        self.assertFalse(asyncio.run(allowed()))

    def test_the_test_sign_in_says_whether_sessions_are_checked(self) -> None:
        admin = {"Authorization": f"Bearer {self._platform_token()}"}
        for refreshable in (True, False):
            self.provider.refreshable = refreshable
            started = self.client.post(
                "/api/platform/auth-providers/legacy/test?interactive=true", headers=admin
            )
            self.assertEqual(started.status_code, 200, started.text)
            code, state = self.provider.authorize(
                started.json()["authorization_url"], sub="root", email="root@example.org"
            )
            answer = self.client.post("/api/auth/callback", json={"code": code, "state": state})
            self.assertIs(answer.json()["received"]["checked_in_sessions"], refreshable)

    def _platform_token(self) -> str:
        return self._platform_admin()["Authorization"].removeprefix("Bearer ")


class PausingTestCase(SessionChecksCase):
    def setUp(self) -> None:
        super().setUp()
        self.client.app.include_router(keys_router)
        self._rule({"group": "/region"})

    def _key_of(self, email: str) -> dict[str, str]:
        with tenant_scope("alpha"), self.sessions() as session:
            _, raw = create_api_key(
                session,
                name="integration",
                scopes=["agent:invoke", "things:read"],
                user_id=self._account(email).id,
                owner_user_id=self._account(email).id,
                tenant_id="alpha",
            )
            session.commit()
        return {"Authorization": f"Bearer {raw}"}

    def _away(self, email: str, days: float) -> None:
        with all_tenants_scope(), self.sessions() as session:
            session.execute(
                update(UserAccount)
                .where(UserAccount.email == email)
                .values(login_confirmed_at=utc_now() - timedelta(days=days))
            )
            session.commit()

    def _actor_of(self, email: str) -> tuple[bool, str]:
        job = SimpleNamespace(owner_user_id=self._account(email).id, owner_api_key_id=None)
        with tenant_scope("alpha"):
            return job_actor(job) is not None, why_nobody(job)

    def test_keys_and_jobs_pause_after_thirty_days(self) -> None:
        self._token("vroni", "/region")
        key, email = self._key_of("vroni@example.org"), "vroni@example.org"
        self._away(email, 29.9)
        self.assertEqual(self.client.get("/api/me", headers=key).status_code, 200)
        self.assertTrue(self._actor_of(email)[0])

        self._away(email, 30.1)
        paused = self.client.get("/api/me", headers=key)
        self.assertEqual(paused.status_code, 403)
        self.assertIn("paused", paused.json()["detail"])
        self.assertEqual(self._actor_of(email), (False, OWNER_PAUSED))

        self._token("vroni", "/region")
        self.assertEqual(self.client.get("/api/me", headers=key).status_code, 200)
        self.assertTrue(self._actor_of(email)[0])

    def test_they_pause_at_once_when_the_login_says_no(self) -> None:
        self._token("vroni", "/region")
        key = self._key_of("vroni@example.org")
        self.assertEqual(self._arrive("vroni", "/other").status_code, 403)
        self.assertEqual(self.client.get("/api/me", headers=key).status_code, 403)
        self.assertEqual(self._actor_of("vroni@example.org"), (False, OWNER_PAUSED))

    def test_invited_people_are_never_paused(self) -> None:
        self._invite("alpha", "mia@example.org")
        key = self._key_of("mia@example.org")  # has never signed in
        self.assertEqual(self.client.get("/api/me", headers=key).status_code, 200)
        self._away("mia@example.org", 400)
        self.assertEqual(self.client.get("/api/me", headers=key).status_code, 200)
        self.assertTrue(self._actor_of("mia@example.org")[0])

    def test_gone_is_not_paused(self) -> None:
        self._token("vroni", "/region")
        self._away("vroni@example.org", 31)
        with tenant_scope("alpha"), self.sessions() as session:
            session.execute(update(UserAccount).values(is_active=False))
            session.commit()
        self.assertEqual(self._actor_of("vroni@example.org"), (False, OWNER_GONE))

    def test_admins_see_what_is_paused_and_what_will_be(self) -> None:
        ada = self._admin()
        for who, days in (("vroni", 31), ("max", 25)):
            self._token(who, "/region")
            self._key_of(f"{who}@example.org")
            self._away(f"{who}@example.org", days)
        self._key_of("ada@example.org")
        for path, email in (("/api/users", "email"), ("/api/keys", "owner_email")):
            items = self.client.get(path, headers=ada).json()["items"]
            seen = {item[email].split("@")[0]: item for item in items}
            self.assertEqual(
                {who: item["is_paused"] for who, item in seen.items()},
                {"vroni": True, "max": False, "ada": False},
            )
            self.assertIsNone(seen["ada"]["pauses_at"])
            self.assertGreater(seen["max"]["pauses_at"], utc_now().isoformat())
        vroni = {"Authorization": "Bearer " + self._token("vroni", "/region")}
        told = [
            self.client.get("/api/me", headers=headers).json()["pause_after_days"]
            for headers in (ada, vroni)
        ]
        self.assertEqual(told, [None, 30])

    def test_event_jobs_subscribe_again_after_a_pause(self) -> None:
        self._token("vroni", "/region")
        self._token("max", "/region")
        with tenant_scope("alpha"), self.sessions() as session:
            session.add(_event_job(self._account("vroni@example.org").id))
            session.commit()

        def asked_after(who: str, days: float) -> bool:
            self._away(f"{who}@example.org", days)
            with self.sessions() as session:
                session.execute(update(Tenant).values(reconcile_id=None))
                session.commit()
            self._token(who, "/region")
            with self.sessions() as session:
                return session.get(Tenant, "alpha").reconcile_id is not None

        self.assertFalse(asked_after("vroni", 1))  # was not paused
        self.assertFalse(asked_after("max", 31))  # has no such job
        self.assertTrue(asked_after("vroni", 31))


def _event_job(owner_user_id: str) -> JobRecord:
    trigger = {"kind": "event", "thing_id": "urn:t:1", "event_name": "changed"}
    now = utc_now()
    return JobRecord(
        id="j1",
        name="On change",
        owner_user_id=owner_user_id,
        created_from_thread_id="t1",
        job_thread_id="t2",
        action={"kind": "prompt", "prompt": "x"},
        action_kind="prompt",
        trigger=trigger,
        trigger_kind="event",
        output={"kind": "narrative"},
        enabled=True,
        created_at=now,
        updated_at=now,
    )
