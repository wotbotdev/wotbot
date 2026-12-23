"""Execution retries must not replay programs after an ambiguous response."""

import asyncio
import json
from unittest.mock import patch

import httpx
import pytest

from wotbot.auth import actor as actor_module
from wotbot.auth.actor import Actor, actor_scope
from wotbot.clients.code_executor import (
    CodeExecutionUncertainError,
    CodeExecutorClient,
    CodeNotRunError,
    format_code_execution_result,
)
from wotbot.core.settings import Settings
from wotbot.tenants.context import all_tenants_scope, tenant_scope


class _RunTokens:
    """Records the tokens a client issues and revokes, without a database."""

    def __init__(self) -> None:
        self.issued: list[tuple[Actor, str]] = []
        self.revoked: list[str] = []

    def issue(self, actor: Actor, tenant_id: str, *, ttl) -> str:
        self.issued.append((actor, tenant_id))
        return f"wbr_test{len(self.issued)}"

    def revoke(self, token: str) -> None:
        self.revoked.append(token)


def _client(run_tokens: _RunTokens | None = None) -> CodeExecutorClient:
    return CodeExecutorClient(settings(), run_tokens=run_tokens or _RunTokens())


def settings():
    return Settings(
        _env_file=None,
        internal_api_key="test-execution-policy",
        code_executor_url="http://executor.test",
        code_executor_retry_attempts=3,
        code_executor_retry_backoff_seconds=0,
    )


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ReadTimeout,
        httpx.WriteTimeout,
        httpx.ReadError,
        httpx.WriteError,
        httpx.RemoteProtocolError,
        httpx.DecodingError,
        408,
        500,
        502,
        503,
        504,
    ],
)
def test_uncertain_execution_is_never_replayed(failure):
    applied = []

    def execute(request):
        # Model an action that completed before the response failed.
        applied.append(request.content)
        if isinstance(failure, int):
            return httpx.Response(failure, json={"detail": "Execution interrupted"})
        raise failure("Response lost", request=request)

    real_client = httpx.AsyncClient
    with (
        patch(
            "wotbot.clients.code_executor.httpx.AsyncClient",
            side_effect=lambda **kw: real_client(transport=httpx.MockTransport(execute), **kw),
        ),
        pytest.raises(CodeExecutionUncertainError, match="may already have applied"),
    ):
        asyncio.run(
            _client().execute(
                session_id="test",
                code="wot.invoke_action('urn:test:device', 'toggle')",
            )
        )
    assert len(applied) == 1


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout])
def test_failures_before_sending_can_retry(failure):
    attempts = 0
    applied = []

    def execute(request):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise failure("Not connected", request=request)
        applied.append(request.content)
        return httpx.Response(200, json={"ok": True, "stdout": "done"})

    real_client = httpx.AsyncClient
    with patch(
        "wotbot.clients.code_executor.httpx.AsyncClient",
        side_effect=lambda **kw: real_client(transport=httpx.MockTransport(execute), **kw),
    ):
        result = asyncio.run(_client().execute(session_id="test", code="pass"))
    assert result["ok"] is True
    assert attempts == 2
    assert len(applied) == 1


def test_a_busy_executor_says_that_nothing_ran_and_is_not_retried():
    attempts = []

    def reject(request):
        attempts.append(request)
        return httpx.Response(429, json={"detail": "Busy. Nothing was run."})

    real_client = httpx.AsyncClient
    with (
        patch(
            "wotbot.clients.code_executor.httpx.AsyncClient",
            side_effect=lambda **kw: real_client(transport=httpx.MockTransport(reject), **kw),
        ),
        pytest.raises(CodeNotRunError, match="Nothing was run"),
    ):
        asyncio.run(_client().execute(session_id="test", code="pass"))
    assert len(attempts) == 1


@pytest.mark.parametrize("body", [b"not JSON", b"[]", b"{}", b'{"ok": "false"}'])
def test_invalid_response_is_uncertain_and_not_retried(body):
    attempts = []

    def execute(request):
        attempts.append(request)
        return httpx.Response(200, content=body)

    real_client = httpx.AsyncClient
    with (
        patch(
            "wotbot.clients.code_executor.httpx.AsyncClient",
            side_effect=lambda **kw: real_client(transport=httpx.MockTransport(execute), **kw),
        ),
        pytest.raises(CodeExecutionUncertainError),
    ):
        asyncio.run(_client().execute(session_id="test", code="pass"))
    assert len(attempts) == 1


@pytest.mark.parametrize("limit", [4, 6])
def test_artifact_read_enforces_actual_size_and_closes_stream(limit):
    class Content(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            for chunk in (b"ab", b"cd", b"ef"):
                yield chunk

        async def aclose(self):
            self.closed = True

    content = Content()

    def download(request):
        assert request.headers["Authorization"] == "Bearer test-execution-policy"
        assert request.url.raw_path == b"/artifacts/chart%20name.png/content"
        # A preview must enforce its byte budget even when metadata underreports size.
        return httpx.Response(200, headers={"Content-Length": "1"}, stream=content)

    real_client = httpx.AsyncClient
    with patch(
        "wotbot.clients.code_executor.httpx.AsyncClient",
        side_effect=lambda **kw: real_client(transport=httpx.MockTransport(download), **kw),
    ):
        read = _client().read_artifact("chart name.png", max_bytes=limit)
        if limit < 6:
            with pytest.raises(ValueError, match="size limit"):
                asyncio.run(read)
        else:
            assert asyncio.run(read) == b"abcdef"
    assert content.closed


def test_cancelled_artifact_read_closes_upstream():
    async def run():
        started = asyncio.Event()

        class Content(httpx.AsyncByteStream):
            closed = False

            async def __aiter__(self):
                yield b"first"
                started.set()
                await asyncio.Event().wait()

            async def aclose(self):
                self.closed = True

        content = Content()
        real_client = httpx.AsyncClient
        with patch(
            "wotbot.clients.code_executor.httpx.AsyncClient",
            side_effect=lambda **kw: real_client(
                transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=content)),
                **kw,
            ),
        ):
            task = asyncio.create_task(_client().read_artifact("image.png", max_bytes=100))
            await asyncio.wait_for(started.wait(), timeout=1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert content.closed

    asyncio.run(run())


def test_saved_data_reaches_the_tool_result():
    saved = {"rows": {"type": "list[3]", "saved_at": 2.0, "data_from": 1.0}}
    for ok in (True, False):
        data = {"ok": ok, "saved_data": saved, "saved_data_until": 9.0, "not_saved": ["model"]}
        assert format_code_execution_result(data) == data
    # Empty means that nothing is saved any more, which the conversation has to learn.
    assert format_code_execution_result({"ok": True, "saved_data": {}})["saved_data"] == {}
    assert "saved_data" not in format_code_execution_result({"ok": True})


def _run(client: CodeExecutorClient, respond) -> list[dict]:
    sent = []

    def execute(request):
        sent.append(json.loads(request.content))
        return respond(request)

    real_client = httpx.AsyncClient
    with patch(
        "wotbot.clients.code_executor.httpx.AsyncClient",
        side_effect=lambda **kw: real_client(transport=httpx.MockTransport(execute), **kw),
    ):
        asyncio.run(client.execute(session_id="chat-1", code="wot.read_property('a', 'b')"))
    return sent


def test_code_reaches_devices_with_a_token_for_the_current_actor_only_while_it_runs():
    member = Actor(scopes=frozenset({"agent:invoke", "things:read"}), user_id="u-1")
    tokens = _RunTokens()
    with tenant_scope("alpha"), actor_scope(member):
        sent = _run(_client(tokens), lambda request: httpx.Response(200, json={"ok": True}))
    assert tokens.issued == [(member, "alpha")]
    assert [body["wot_token"] for body in sent] == ["wbr_test1"]
    assert tokens.revoked == ["wbr_test1"]

    # Also when the execution fails.
    tokens = _RunTokens()
    with tenant_scope("alpha"), actor_scope(member), pytest.raises(CodeExecutionUncertainError):
        _run(_client(tokens), lambda request: httpx.Response(500, json={"detail": "boom"}))
    assert tokens.revoked == ["wbr_test1"]


def test_device_access_lasts_through_every_attempt_of_one_execution():
    client = CodeExecutorClient(
        Settings(
            _env_file=None,
            code_executor_retry_attempts=3,
            code_executor_retry_backoff_seconds=1.0,
        )
    )
    # Three attempts of up to 60 s, 1 s and 2 s of backoff, and a margin.
    assert client._run_token_ttl(60).total_seconds() == 3 * 60 + 1 + 2 + 30


def test_code_gets_no_device_access_without_an_actor_or_a_single_tenant(monkeypatch):
    tokens = _RunTokens()
    with all_tenants_scope():
        sent = _run(_client(tokens), lambda request: httpx.Response(200, json={"ok": True}))
    assert sent[0]["wot_token"] is None

    monkeypatch.setattr(actor_module, "_unbound", None)
    sent = _run(_client(tokens), lambda request: httpx.Response(200, json={"ok": True}))
    assert sent[0]["wot_token"] is None
    assert tokens.issued == []


def test_artifacts_are_made_for_and_read_by_the_current_tenant():
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "expires_at": "2026-01-01T00:00:00Z"})

    async def use(client):
        await client.execute(session_id="chat-1", code="1")
        await client.artifact_metadata("a.csv")
        await client.read_artifact("a.csv", max_bytes=1000)

    real_client = httpx.AsyncClient
    with (
        patch(
            "wotbot.clients.code_executor.httpx.AsyncClient",
            side_effect=lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw),
        ),
        tenant_scope("alpha"),
    ):
        asyncio.run(use(_client()))

    made, read = requests[:1], requests[1:]
    assert [json.loads(request.content)["owner"] for request in made] == ["alpha"]
    assert [request.url.path for request in read] == [
        "/artifacts/a.csv/metadata",
        "/artifacts/a.csv/content",
    ]
    assert [request.headers["x-artifact-owner"] for request in read] == ["alpha"] * 2


def test_reading_an_artifact_outside_a_tenant_names_an_owner_that_has_none():
    from wotbot.tenants.context import bind_platform

    def read_headers():
        bind_platform()
        return _client()._read_headers()

    import contextvars

    headers = contextvars.copy_context().run(read_headers)
    # Never left out: without it the executor would serve anyone's.
    assert headers["X-Artifact-Owner"] == ""


@pytest.mark.parametrize("route", ["agent", "a2a"])
@pytest.mark.parametrize("grant", [False, True])
def test_agent_download_binds_the_authenticated_tenant(route, grant, monkeypatch):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from wotbot.agent_api.http import install_downloads
    from wotbot.auth.models import User
    from wotbot.tenants.context import current_tenant_id

    app = FastAPI()
    install_downloads(app, settings())
    user = User(user_id="user", tenant_id="alpha", api_key_id="key", scopes=["agent:invoke"])
    monkeypatch.setattr("wotbot.agent_api.http.get_api_key_user", lambda *a, **kw: user)
    monkeypatch.setattr(
        "wotbot.agent_api.downloads.ArtifactDownloadLinks.authorize", AsyncMock(return_value=user)
    )
    record = SimpleNamespace(
        name="file",
        media_type="text/plain",
        panel_version_id=None,
        expires_at=None,
        artifact_metadata={},
        legacy_content=None,
        executor_artifact_id="file",
    )
    monkeypatch.setattr(
        "wotbot.agent_api.artifacts.ArtifactStore.get", AsyncMock(return_value=record)
    )

    @asynccontextmanager
    async def stream(client, identifier):
        assert client._read_headers()["X-Artifact-Owner"] == "alpha"

        async def data():
            yield current_tenant_id().encode()

        yield SimpleNamespace(status_code=200, headers={}, aiter_bytes=data)

    monkeypatch.setattr(CodeExecutorClient, "stream_artifact", stream)
    url = f"/{route}/artifacts/file"
    if grant:
        response = TestClient(app).get(url + "?downloadToken=grant")
    else:
        response = TestClient(app).get(url, headers={"Authorization": "Bearer key"})
    assert response.text == "alpha"


@pytest.mark.parametrize(("limit", "waits"), [(30, 50), (None, 330)])
def test_the_executor_is_told_the_limit_and_gets_time_to_answer(limit, waits):
    sent = []

    def execute(request):
        sent.append((json.loads(request.content), request.extensions["timeout"]["read"]))
        return httpx.Response(200, json={"ok": True})

    real_client = httpx.AsyncClient
    with patch(
        "wotbot.clients.code_executor.httpx.AsyncClient",
        side_effect=lambda **kw: real_client(transport=httpx.MockTransport(execute), **kw),
    ):
        asyncio.run(
            _client().execute(session_id=None, code="pass", timeout_seconds=limit, nesting=2)
        )
    [(body, read_timeout)] = sent
    assert (body["timeout_seconds"], body["nesting"], read_timeout) == (limit, 2, waits)


def test_the_executor_may_have_a_key_of_its_own():
    shared = Settings(_env_file=None, internal_api_key="ui", code_executor_api_key="")
    own = Settings(_env_file=None, internal_api_key="ui", code_executor_api_key="executor")
    assert CodeExecutorClient(shared)._headers() == {"Authorization": "Bearer ui"}
    assert CodeExecutorClient(own)._headers() == {"Authorization": "Bearer executor"}
