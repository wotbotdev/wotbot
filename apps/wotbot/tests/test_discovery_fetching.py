"""Fetching from external sources, against a local HTTP server."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from wotbot.discovery.detection import DetectionContext
from wotbot.discovery.errors import (
    SourceAuthenticationError,
    SourceProtocolError,
    SourceResponseTooLargeError,
    SourceUnavailableError,
    UnsafeUrlError,
)
from wotbot.discovery.http import BoundedHttpClient
from wotbot.discovery.models import CandidateDraft, SourceDefinition
from wotbot.discovery.providers.base import credential_headers, dataset_document, trusted_json

_HOMEPAGE = """<html lang="de"><head><title> Offene
  Daten </title><meta name="description" content="Portal der Region"></head>
<body><img class="site-logo" alt="Region Beispiel"><a href="/catalog">Katalog</a></body></html>"""


def on_server(check: Callable) -> list[tuple[str, str, dict]]:
    """Run ``check(base_url)`` against the server and return the requests it got."""
    seen: list[tuple[str, str, dict]] = []

    async def handle(request: web.Request) -> web.StreamResponse:
        seen.append((request.method, request.path, dict(request.headers)))
        name = request.path.strip("/")
        if name.isdigit():
            return web.Response(status=int(name))
        if name == "loop":
            raise web.HTTPFound("/loop")
        if name == "nowhere":
            return web.Response(status=302)
        if name == "see-other":
            raise web.HTTPSeeOther("/echo")
        if name == "temporary":
            raise web.HTTPTemporaryRedirect("/echo")
        if name == "elsewhere":
            raise web.HTTPFound(f"http://localhost:{request.url.port}/echo")
        if name == "text":
            return web.Response(text="not json")
        if name == "home":
            return web.Response(text=_HOMEPAGE, content_type="text/html")
        if name == "chunked":  # no Content-Length to go by
            response = web.StreamResponse()
            await response.prepare(request)
            await response.write(b"x" * 200)
            return response
        return web.json_response({"method": request.method, "body": await request.text()})

    async def run() -> None:
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", handle)
        async with TestServer(app, host="127.0.0.1") as server:
            await check(str(server.make_url("/")).rstrip("/"))

    asyncio.run(run())
    return seen


def client(**overrides) -> BoundedHttpClient:
    return BoundedHttpClient(mode="trusted", **overrides)


def source(scheme: str = "nosec", **credential: str) -> SourceDefinition:
    return SourceDefinition(
        id="s",
        provider="p",
        title="S",
        network_access="private",
        security_scheme=scheme,
        credential=credential,
    )


def test_redirects_keep_or_drop_the_body_as_http_says() -> None:
    async def check(base: str) -> None:
        kept = await client().request("POST", f"{base}/temporary", json_body={"a": 1})
        assert kept.json() == {"method": "POST", "body": '{"a": 1}'}
        dropped = await client().request("POST", f"{base}/see-other", json_body={"a": 1})
        assert dropped.json() == {"method": "GET", "body": ""}

    on_server(check)


def test_redirects_and_requests_are_limited() -> None:
    async def check(base: str) -> None:
        for path in ("loop", "nowhere"):
            with pytest.raises(SourceProtocolError, match="redirect limit"):
                await client(max_requests=None).get(f"{base}/{path}")
        limited = client(max_requests=1)
        await limited.get(f"{base}/echo")
        with pytest.raises(SourceProtocolError, match="request limit"):
            await limited.get(f"{base}/echo")

    assert len(on_server(check)) == 4 + 1 + 1


def test_a_response_is_never_read_beyond_its_limit() -> None:
    async def check(base: str) -> None:
        for path in ("home", "chunked"):
            with pytest.raises(SourceResponseTooLargeError):
                await client(max_bytes=100).get(f"{base}/{path}")

    on_server(check)


def test_a_credential_does_not_follow_a_redirect_to_another_origin() -> None:
    async def check(base: str) -> None:
        with pytest.raises(UnsafeUrlError):
            await trusted_json("GET", f"{base}/elsewhere", source=source("bearer", token="t"))
        assert (await trusted_json("GET", f"{base}/elsewhere", source=source()))["method"] == "GET"

    seen = on_server(check)
    assert [path for _method, path, _headers in seen] == ["/elsewhere", "/elsewhere", "/echo"]


def test_public_sources_cannot_reach_the_local_network() -> None:
    async def check(base: str) -> None:
        for url in (base, "http://[::1]/", "http://169.254.169.254/", "http://u:p@example.org/"):
            with pytest.raises(UnsafeUrlError):
                await BoundedHttpClient(mode="public").get(url)

    assert on_server(check) == []


def test_answers_of_a_source_are_told_apart() -> None:
    async def check(base: str) -> None:
        for path, error in (
            ("401", SourceAuthenticationError),
            ("403", SourceAuthenticationError),
            ("500", SourceUnavailableError),
            ("text", SourceProtocolError),
        ):
            with pytest.raises(error):
                await trusted_json("GET", f"{base}/{path}", source=source())

    on_server(check)


@pytest.mark.parametrize(
    ("scheme", "credential", "expected"),
    [
        ("nosec", {"token": "t"}, {}),
        ("apikey", {"apiKey": "k"}, {"X-Api-Key": "k"}),
        ("bearer", {"token": "t"}, {"Authorization": "Bearer t"}),
        ("oauth2", {"access_token": "t"}, {"Authorization": "Bearer t"}),
        ("basic", {"username": "a", "password": ""}, {"Authorization": "Basic YTo="}),
        ("basic", {"username": "a"}, {}),
        ("bearer", {}, {}),
    ],
)
def test_credentials_become_headers(scheme, credential, expected) -> None:
    assert credential_headers(source(scheme, **credential)) == expected


def test_a_homepage_is_fetched_once_and_describes_the_source() -> None:
    async def check(base: str) -> None:
        context = DetectionContext(url=f"{base}/home", http=client())
        page = await context.homepage()
        assert await context.homepage() is page
        assert page.ok and page.root == context.root == base
        assert page.links == [f"{base}/catalog"]
        assert page.metadata() == {
            "title": "Offene Daten",
            "description": "Portal der Region. Region Beispiel",
            "tags": ("external source", "open data", "de"),
        }
        assert len(context.evidence) == 1

    assert len(on_server(check)) == 1


def test_a_dataset_becomes_downloads_and_service_links() -> None:
    candidate = CandidateDraft(
        provider="p",
        source_id="s",
        external_id="roads",
        kind="dataset",
        title="Straßen",
        links=({"url": "https://portal/roads", "media_type": "text/html"},),
    )
    document = dataset_document(
        candidate,
        [
            {"id": "1", "title": "Straßen CSV", "media_type": "text/csv", "size_bytes": 5},
            {"id": "2", "title": "Straßen CSV", "format": "CSV"},
            {"id": "3", "resource_type": "api", "url": "https://api/roads"},
        ],
    )
    # Two resources of one name stay two actions.
    assert len(document["actions"]) == 2
    first = next(iter(document["actions"].values()))
    assert first["forms"][0]["wotbot:resourceId"] == "1"
    assert first["forms"][0]["response"] == {"contentType": "text/csv"}
    assert "size: 5 bytes" in first["description"]
    assert [(link["rel"], link["href"]) for link in document["links"]] == [
        ("alternate", "https://portal/roads"),
        ("service", "https://api/roads"),
    ]
    assert json.dumps(document)
