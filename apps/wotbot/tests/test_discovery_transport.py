"""Core discovery HTTP, persistence and batching contracts."""

from __future__ import annotations

import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlparse

from wotbot.discovery.errors import UnsafeUrlError
from wotbot.discovery.http import BoundedHttpClient
from wotbot.discovery.models import CandidateDraft, CandidateRecord
from wotbot.discovery.service import _management_sources
from wotbot.discovery.source_models import SourceRecord
from wotbot.discovery.store import CandidateStore, DownloadStore, reset_clients


class PublicRedirectPolicyTestCase(unittest.IsolatedAsyncioTestCase):
    """Measured against real portals: refusing every origin change was too strict."""

    @staticmethod
    def _redirecting(location: str) -> MagicMock:
        redirect = MagicMock(status=302, headers={"Location": location})
        redirect.release = MagicMock()
        final = MagicMock(status=200, headers={})
        session = MagicMock()
        session.request = AsyncMock(side_effect=[redirect, final])
        session.close = AsyncMock()
        return session

    async def test_a_public_probe_may_upgrade_http_to_https(self) -> None:
        session = self._redirecting("https://portal.example/")
        client = BoundedHttpClient(mode="public", max_requests=None)
        with (
            patch("wotbot.discovery.http.aiohttp.ClientSession", return_value=session),
            patch(
                "wotbot.discovery.http.resolve_public",
                new=AsyncMock(return_value=(urlparse("https://portal.example/"), ["203.0.113.1"])),
            ),
        ):
            _session, response = await client.stream("http://portal.example/")
        self.assertEqual(response.status, 200)

    async def test_a_public_probe_may_follow_a_bare_to_www_redirect(self) -> None:
        session = self._redirecting("https://www.portal.example/data/")
        client = BoundedHttpClient(mode="public", max_requests=None)
        with (
            patch("wotbot.discovery.http.aiohttp.ClientSession", return_value=session),
            patch(
                "wotbot.discovery.http.resolve_public",
                new=AsyncMock(
                    return_value=(urlparse("https://www.portal.example/data/"), ["203.0.113.1"])
                ),
            ),
        ):
            _session, response = await client.stream("https://portal.example/data/")
        self.assertEqual(response.status, 200)

    async def test_the_address_policy_still_runs_on_every_hop(self) -> None:
        """Allowing an origin change must not let a redirect reach a private address."""
        session = self._redirecting("https://internal.example/")
        client = BoundedHttpClient(mode="public", max_requests=None)
        with (
            patch("wotbot.discovery.http.aiohttp.ClientSession", return_value=session),
            patch(
                "wotbot.discovery.http.resolve_public",
                new=AsyncMock(
                    side_effect=[
                        (urlparse("https://portal.example/"), ["203.0.113.1"]),
                        UnsafeUrlError("Public source resolves to a non-public network address"),
                    ]
                ),
            ),
            self.assertRaisesRegex(UnsafeUrlError, "non-public network address"),
        ):
            await client.stream("https://portal.example/")

    async def test_a_credentialled_public_request_still_cannot_change_origin(self) -> None:
        session = self._redirecting("https://elsewhere.example/")
        client = BoundedHttpClient(mode="public", max_requests=None)
        with (
            patch("wotbot.discovery.http.aiohttp.ClientSession", return_value=session),
            patch(
                "wotbot.discovery.http.resolve_public",
                new=AsyncMock(return_value=(urlparse("https://portal.example/"), ["203.0.113.1"])),
            ),
            self.assertRaisesRegex(UnsafeUrlError, "cannot redirect across origins"),
        ):
            await client.stream(
                "https://portal.example/",
                headers={"Authorization": "secret"},
                credentialed=True,
            )


class ConnectionBudgetTestCase(unittest.IsolatedAsyncioTestCase):
    """Phase 3: a page of results must not cost a connection per row."""

    async def asyncSetUp(self) -> None:
        await reset_clients()

    async def asyncTearDown(self) -> None:
        await reset_clients()

    async def test_a_page_of_candidates_is_written_in_one_round_trip(self) -> None:
        writes: list[tuple[str, int]] = []

        class Pipeline:
            def set(self, key: str, _value: str, *, ex: int) -> Pipeline:
                writes.append((key, ex))
                return self

            async def execute(self) -> list[bool]:
                return [True] * len(writes)

        client = MagicMock()
        client.aclose = AsyncMock()
        client.pipeline = MagicMock(return_value=Pipeline())
        records = [
            CandidateRecord.from_draft(
                CandidateDraft(
                    provider="udata",
                    source_id="source-a",
                    external_id=f"dataset-{index}",
                    kind="dataset",
                    title=f"Dataset {index}",
                ),
                scope_kind="thread",
                scope_id="thread-a",
            )
            for index in range(25)
        ]
        with patch("wotbot.discovery.store.redis.from_url", return_value=client) as from_url:
            identifiers = await CandidateStore("redis://x").put_many(records)

        self.assertEqual(len(identifiers), 25)
        self.assertEqual(len(set(identifiers)), 25, "candidate ids must be unguessable and unique")
        self.assertEqual(len(writes), 25)
        # One client, one pipeline: not one connection per candidate.
        from_url.assert_called_once()
        client.pipeline.assert_called_once()

    async def test_the_pooled_client_is_reused_across_operations(self) -> None:
        client = MagicMock()
        client.aclose = AsyncMock()
        client.get = AsyncMock(return_value=None)
        with patch("wotbot.discovery.store.redis.from_url", return_value=client) as from_url:
            store = DownloadStore("redis://x")
            for _ in range(5):
                with self.assertRaises(ValueError):
                    await store.get("a" * 43)
        # Five lookups, one client: the pool is reused instead of reconnecting.
        from_url.assert_called_once()
        self.assertEqual(client.get.await_count, 5)


class SourceListingQueryTestCase(unittest.TestCase):
    """Phase 3: rendering a page must not open two sessions per row."""

    def test_the_management_page_uses_one_session_and_two_batch_queries(self) -> None:
        records = [
            SourceRecord(
                id=f"source-{index}",
                provider="udata",
                external_id=f"https://data{index}.example",
                title=f"Portal {index}",
                description="",
                tags=[],
                config={"url": f"https://data{index}.example"},
                network_access="public",
                security_name="source_sc",
                security_scheme="nosec",
            )
            for index in range(25)
        ]
        session = MagicMock()
        with (
            patch("wotbot.discovery.service.credential_schemes", return_value={}) as schemes,
            patch("wotbot.discovery.service.dependent_counts", return_value={}) as counts,
        ):
            items = _management_sources(session, records)

        self.assertEqual(len(items), 25)
        schemes.assert_called_once()
        counts.assert_called_once()
        self.assertEqual(items[0]["dependent_thing_count"], 0)
        self.assertNotIn("credentials", json.dumps(items))
