"""The MCP assistant profile over the real shared database, graph lifecycle and SDK."""

import asyncio
import base64
import json
from contextlib import asynccontextmanager
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx
import pytest
from fastapi import FastAPI
from langchain_core.messages import AIMessage
from langgraph.types import interrupt
from mcp.types import CallToolRequestParams

from wotbot.auth.models import User
from wotbot.core.database import get_session_factory
from wotbot.core.settings import Settings
from wotbot.core.time import utc_now
from wotbot.mcp.server import MCPToolRuntime, assistant_tools
from wotbot.threads.models import Thread

from .test_a2a import anyio_backend as anyio_backend  # noqa: PLC0414
from .test_a2a import environment as environment  # noqa: PLC0414
from .test_a2a import fake_executor, finish, graph_for, request, running

pytestmark = [pytest.mark.integration, pytest.mark.anyio]


def principal(owner):
    return User(
        user_id="same-admin",
        tenant_id="default",
        api_key_id=owner,
        scopes=["agent:invoke", "things:operate", "things:read"],
        auth_type="api_key",
    )


def install_assistant(runtime, monkeypatch, owner):
    monkeypatch.setattr("wotbot.mcp.server.request_user", lambda: principal(owner))
    return MCPToolRuntime(get_runtime=lambda: runtime.service, settings=runtime.settings)


async def call(profile, name, **arguments):
    return await profile._call_tool(None, CallToolRequestParams(name=name, arguments=arguments))


def reply(task, response):
    return [{"requestId": task["pending"][0]["requestId"], "response": response}]


async def test_tenant_switches_leave_delegation_listed(environment, monkeypatch):
    """Feature switches gate agent tools inside the graph, not the delegation tools."""
    from wotbot.api_keys.models import ApiKey
    from wotbot.auth.providers import get_agent_principal
    from wotbot.tenants.store import create_tenant

    tenant_id = f"team-{uuid4()}"
    owner = environment[0]
    with get_session_factory()() as session:
        create_tenant(
            session,
            tenant_id=tenant_id,
            title="Team",
            features={
                "automation": False,
                "code_execution": False,
                "thing_operations": False,
                "panels": False,
            },
        )
        session.get(ApiKey, owner).tenant_id = tenant_id
        session.commit()
    monkeypatch.setattr("wotbot.mcp.server.request_user", lambda: get_agent_principal(owner))
    mcp = MCPToolRuntime(get_runtime=lambda: None, settings=Settings())
    result = await mcp._list_tools(None, None)
    assert {tool.name for tool in result.tools} == set(mcp.tools) - {"panel_search", "panel_get"}
    assert (await call(mcp, "panel_search")).is_error
    assert (await call(mcp, "panel_get", panelId="unknown")).is_error


async def test_panel_tools_find_visible_panels_and_only_reuse_the_calling_keys_views(
    environment, monkeypatch
):
    from dataclasses import replace

    from wotbot.agent_api.outputs import publish_panel
    from wotbot.auth.actor import actor_for, actor_scope
    from wotbot.panels.service import PanelService
    from wotbot.views.tokens import read_view_token

    owner, _, other, *_ = environment
    caller = replace(principal(owner), account_id="creator")
    monkeypatch.setattr("wotbot.mcp.server.request_user", lambda: caller)
    settings = Settings(view_signing_key="test-signing-key")
    mcp = MCPToolRuntime(get_runtime=lambda: None, settings=settings)

    def save(title, thing_id):
        with actor_scope(actor_for(caller)):
            return publish_panel(
                settings=settings,
                owner=owner,
                task_id="test",
                thread_id="private",
                call_id=uuid4().hex,
                panel_id=None,
                base_version_id=None,
                title=title,
                html="<script>privateSource()</script>",
                capabilities=[{"thingId": thing_id, "ops": ["readProperty"]}],
                data={},
            )

    first = save("Lamp 100%", "urn:lamp")
    second = save("Kitchen lamp", "urn:lamp")
    save("Lamp 2", "urn:lamp-2")
    filters = {"query": "LAMP", "thingId": "urn:lamp", "limit": 1}
    page = (await call(mcp, "panel_search", **filters)).structured_content
    [summary] = page["panels"]
    assert set(summary) == {"panelId", "panelVersionId", "title", "createdAt", "updatedAt"}
    assert summary["panelId"] == second["panelId"]
    cursor = page["nextCursor"]
    page = (await call(mcp, "panel_search", **filters, cursor=cursor)).structured_content
    assert page["nextCursor"] is None
    assert [p["panelId"] for p in page["panels"]] == [first["panelId"]]
    assert (await call(mcp, "panel_search", query="changed", cursor=cursor)).is_error
    assert (await call(mcp, "panel_search", limit=51)).is_error
    literal = (await call(mcp, "panel_search", query="%")).structured_content
    assert literal["panels"] == page["panels"]

    panel_id = first["panelId"]
    with get_session_factory()() as session, actor_scope(actor_for(caller)):
        service = PanelService(session)
        service.update_panel(panel_id, title="Renamed")
        latest = service.latest_version_id(panel_id)
    opened = (await call(mcp, "panel_get", panelId=panel_id)).structured_content
    assert opened["title"] == "Renamed"
    assert opened["panelVersionId"] == latest != first["panelVersionId"]
    assert opened["panelUrl"] == first["panelUrl"]
    assert set(opened) == set(summary) | {"viewUrl", "panelUrl"}
    # The rename made no artifact, but the link still opens the version returned.
    named = read_view_token(settings, opened["viewUrl"].split("/v/")[1])
    assert (named[0], named[2]) == (owner, latest)

    caller = principal(other)
    assert (await call(mcp, "panel_search")).structured_content["panels"] == []
    assert (await call(mcp, "panel_get", panelId=panel_id)).is_error
    assert (await call(mcp, "panel_search", **filters, cursor=cursor)).is_error
    for permitted in (
        replace(caller, account_id="creator"),
        replace(caller, scopes=[*caller.scopes, "things:write"]),
    ):
        caller = permitted
        fallback = (await call(mcp, "panel_get", panelId=panel_id)).structured_content
        assert fallback == {k: v for k, v in opened.items() if k != "viewUrl"}
    caller = replace(principal(owner), scopes=["agent:invoke"])
    assert (await call(mcp, "panel_search")).is_error
    assert (await call(mcp, "panel_get", panelId=panel_id)).is_error


async def test_mcp_continues_a2a_conversations_of_the_same_key(environment, monkeypatch):
    owner, _, other, *_ = environment
    seen = []

    async def node(state):
        seen.append(len(state["messages"]))
        return {"messages": [AIMessage(content="Assistant answer")]}

    async with running(graph_for(node)) as runtime:
        runtime.owner = owner
        assistant = install_assistant(runtime, monkeypatch, owner)
        first = await runtime.admit(owner, request())
        await finish(runtime, first.task)
        followup = await call(
            assistant,
            "ask_wotbot",
            requestId=str(uuid4()),
            message="Again",
            contextId=first.task.context_id,
        )
        assert not followup.is_error, followup
        task = followup.structured_content
        assert task["contextId"] == first.task.context_id and task["status"] == "completed"
        assert seen == [1, 3]  # The MCP turn continued the A2A conversation.
        with get_session_factory()() as session:
            thread = session.get(Thread, task["contextId"])
            assert thread.kind == "a2a" and thread.owner_api_key_id == owner
        listed = (
            await call(assistant, "task_list", contextId=first.task.context_id)
        ).structured_content
        assert {item["taskId"] for item in listed["tasks"]} == {first.task.id, task["taskId"]}
        assert "result" not in task
        monkeypatch.setattr("wotbot.mcp.server.request_user", lambda: principal(other))
        assert (await call(assistant, "task_get", taskId=task["taskId"])).is_error
        assert (
            await call(
                assistant,
                "ask_wotbot",
                requestId=str(uuid4()),
                message="Hijack",
                contextId=first.task.context_id,
            )
        ).is_error
        assert (await call(assistant, "task_list")).structured_content["total"] == 0


async def test_request_ids_deduplicate_retries_and_keep_public_task_ids(environment, monkeypatch):
    owner = environment[0]
    executions = []

    async def node(state):
        executions.append(state["messages"][-1].content)
        return {"messages": [AIMessage(content="Done")]}

    async with running(graph_for(node)) as runtime:
        assistant = install_assistant(runtime, monkeypatch, owner)
        first = await call(assistant, "ask_wotbot", requestId="example", message="Hello")
        assert not first.is_error, first
        task = first.structured_content
        # Existing assistant identities must keep their public IDs.
        assert task["taskId"] == str(uuid5(NAMESPACE_URL, f"wotbot:a2a:{owner}:example"))
        retry = await call(assistant, "ask_wotbot", requestId="example", message="Hello")
        assert retry.structured_content["taskId"] == task["taskId"]
        changed = await call(assistant, "ask_wotbot", requestId="example", message="Other")
        assert changed.is_error
        data = await call(assistant, "ask_wotbot", requestId="data", data={"lamp": 1})
        assert data.structured_content["status"] == "completed", data
        assert executions == ["Hello", '{"lamp": 1}']


async def test_dedup_disconnect_cancel_and_resume(environment, monkeypatch):
    owner = environment[0]
    entered, release = asyncio.Event(), asyncio.Event()
    effects = []

    async def slow(state):
        entered.set()
        await release.wait()
        effects.append(42)
        return {"messages": [AIMessage(content="Written")]}

    async with running(graph_for(slow)) as runtime:
        assistant = install_assistant(runtime, monkeypatch, owner)
        arguments = {"requestId": "write-once", "message": "Set it to 42", "waitSeconds": 0}
        first = (await call(assistant, "ask_wotbot", **arguments)).structured_content
        await asyncio.wait_for(entered.wait(), 5)
        assert first["status"] in {"submitted", "working"}
        retry = (await call(assistant, "ask_wotbot", **arguments)).structured_content
        assert first["taskId"] == retry["taskId"]
        # A client that gives up waiting leaves the work running.
        waiting = asyncio.create_task(
            call(assistant, "task_get", taskId=first["taskId"], waitSeconds=30)
        )
        await asyncio.sleep(0.02)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert not runtime.runners[first["taskId"]].done()
        release.set()
        done = await call(assistant, "task_get", taskId=first["taskId"], waitSeconds=5)
        assert done.structured_content["status"] == "completed"
        assert effects == [42]
        assert (await call(assistant, "task_cancel", taskId=first["taskId"])).is_error

    async def stuck(state):
        await asyncio.Event().wait()

    async with running(graph_for(stuck)) as runtime:
        assistant = install_assistant(runtime, monkeypatch, owner)
        running_task = (
            await call(assistant, "ask_wotbot", requestId="stuck", message="Wait", waitSeconds=0)
        ).structured_content
        cancelled = await call(assistant, "task_cancel", taskId=running_task["taskId"])
        assert cancelled.structured_content["status"] == "canceled", cancelled
        assert runtime.runners.get(running_task["taskId"]) is None or (
            runtime.runners[running_task["taskId"]].done()
        )

    async def confirmation(state):
        answer = interrupt({"kind": "confirmation", "question": "Proceed?"})
        if answer["approved"]:
            effects.append(42)
        return {"messages": [AIMessage(content="Done")]}

    async with running(graph_for(confirmation)) as runtime:
        assistant = install_assistant(runtime, monkeypatch, owner)
        paused = (
            await call(assistant, "ask_wotbot", requestId="pause", message="Set it to 42")
        ).structured_content
        assert paused["status"] == "input_required", paused
        assert effects == [42]
        assert (
            await call(
                assistant,
                "task_resume",
                taskId=paused["taskId"],
                requestId="bad-reply",
                replies=reply(paused, {"goto": "finish"}),
            )
        ).is_error
        resumed = await call(
            assistant,
            "task_resume",
            taskId=paused["taskId"],
            requestId="approve",
            replies=reply(paused, {"approved": True}),
        )
        assert resumed.structured_content["status"] == "completed", resumed
        assert effects == [42, 42]


@asynccontextmanager
async def serve(app):
    import uvicorn

    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_level="error")
    )
    serving = asyncio.create_task(server.serve())
    while not server.started:
        if serving.done():
            await serving
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        await serving


async def test_official_mcp_client_and_auth(environment):
    import httpx2
    from mcp.client import Client
    from mcp.client.streamable_http import streamable_http_client

    from wotbot.a2a.server import install_downloads
    from wotbot.agent_api.outputs import ArtifactCollector

    owner, token, _other, other_token, limited = environment

    async def node(state):
        return {"messages": [AIMessage(content="SDK assistant answer")]}

    async with running(graph_for(node)) as runtime:
        runtime.owner = owner
        # Match the SDK client's Host header and expected MCP Apps frame origin
        # even when running from a checkout with a deployment .env file.
        settings = Settings(
            registry_public_url="http://localhost:8000", public_ui_origin="http://localhost:3000"
        )
        mcp = MCPToolRuntime(get_runtime=lambda: runtime.service, settings=settings)
        endpoint = "/mcp/assistant"
        app = FastAPI()
        mcp.install(app)
        install_downloads(app, settings)
        async with mcp.lifespan(), serve(app) as base:
            # Supply an allowed public host while exercising real network transport.
            async with (
                httpx2.AsyncClient(
                    headers={"Authorization": "Bearer " + token, "Host": "localhost:8000"}
                ) as http,
                Client(streamable_http_client(base + endpoint, http_client=http)) as client,
            ):
                assert client.server_capabilities.resources is not None
                # MCP Apps: one fixed view page, framing only the WoTBot UI.
                assert "io.modelcontextprotocol/ui" in (client.server_capabilities.extensions or {})
                [view] = (await client.list_resources()).resources
                assert view.uri == "ui://wotbot/view"
                assert view.mime_type == "text/html;profile=mcp-app"
                shell = (await client.read_resource("ui://wotbot/view")).contents[0]
                assert shell.mime_type == "text/html;profile=mcp-app"
                assert shell.meta == {
                    "ui": {
                        "csp": {"frameDomains": ["http://localhost:3000"]},
                        "prefersBorder": False,
                    }
                }
                assert "ui/notifications/tool-result" in shell.text
                listing = await client.list_tools()
                linked = {
                    t.name for t in listing.tools if (t.meta or {}).get("ui", {}).get("resourceUri")
                }
                assert linked == {
                    "ask_wotbot",
                    "task_get",
                    "task_resume",
                    "artifact_get",
                    "panel_get",
                } & {t.name for t in listing.tools}
                names = {t.name for t in listing.tools}
                from wotbot.agent.tool_access import TOOL_SCOPES

                scopes = set(principal(owner).scopes)
                assert names == {
                    name for name in assistant_tools() if set(TOOL_SCOPES.get(name, ())) <= scopes
                }
                result = await client.call_tool(
                    "ask_wotbot", {"requestId": "sdk-chat", "message": "Hello"}
                )
                assert not result.is_error, result
                task = result.structured_content
                assert task["status"] == "completed"
                collector = ArtifactCollector(
                    settings=runtime.settings,
                    owner=owner,
                    task_id=task["taskId"],
                )
                artifacts = await collector.record_tool_result(
                    "get_current_time", {"time": "now"}, "sdk-artifact"
                )
                artifact = await client.call_tool(
                    "artifact_get", {"artifactId": artifacts[0].artifact_id}
                )
                assert not artifact.is_error, artifact
                link = next(part for part in artifact.content if part.type == "resource_link")
                resource = await client.read_resource(str(link.uri))
                descriptor = json.loads(resource.contents[0].text)
                assert descriptor["artifactId"] == artifacts[0].artifact_id
                assert descriptor["artifact"]["parts"][0]["data"]["result"] == {"time": "now"}
                empty = await client.call_tool("ask_wotbot", {"requestId": "sdk-empty"})
                assert empty.is_error and "Provide message, data" in empty.content[0].text
            async with (
                httpx2.AsyncClient(
                    headers={"Authorization": "Bearer " + other_token, "Host": "localhost:8000"}
                ) as http,
                Client(streamable_http_client(base + endpoint, http_client=http)) as client,
            ):
                assert (await client.call_tool("task_get", {"taskId": task["taskId"]})).is_error
            async with httpx.AsyncClient(base_url=base, headers={"Host": "localhost:8000"}) as http:
                assert (
                    await http.post(
                        endpoint, json={}, headers={"Authorization": "Bearer " + limited}
                    )
                ).status_code == 403
                from wotbot.api_keys.store import create_api_key

                with get_session_factory()() as session:
                    _, platform = create_api_key(
                        session, "root", "platform", ["platform:manage"], tenant_id=None
                    )
                for denied in (
                    {"Authorization": "Bearer " + platform},
                    {"Authorization": "Bearer " + token, "X-WoTBot-Tenant": "default"},
                ):
                    assert (await http.post(endpoint, json={}, headers=denied)).status_code == 403
                assert (await http.post(endpoint, json={})).status_code == 401
                # A session ID is never sufficient authorization, even for another
                # valid key belonging to the same administrator.
                headers = {
                    "Authorization": "Bearer " + token,
                    "Accept": "application/json, text/event-stream",
                }
                initialized = await http.post(
                    endpoint,
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-11-25",
                            "capabilities": {},
                            "clientInfo": {"name": "session-isolation", "version": "1"},
                        },
                    },
                )
                assert initialized.status_code == 200
                headers.update(
                    {
                        "Mcp-Session-Id": initialized.headers["mcp-session-id"],
                        "Mcp-Protocol-Version": "2025-11-25",
                    }
                )
                await http.post(
                    endpoint,
                    headers=headers,
                    json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                )
                stolen = await http.post(
                    endpoint,
                    headers={**headers, "Authorization": "Bearer " + other_token},
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                )
                assert stolen.status_code == 404
                owned = await http.post(
                    endpoint,
                    headers=headers,
                    json={"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
                )
                assert owned.status_code == 200
                await http.delete(endpoint, headers=headers)


async def test_mcp_image_file_links_and_expiry(environment, monkeypatch):
    from wotbot.a2a.server import install_downloads
    from wotbot.agent_api.models import AgentArtifactRecord
    from wotbot.agent_api.outputs import ArtifactCollector

    owner, _, other, *_ = environment

    async def node(state):
        return {"messages": [AIMessage(content="done")]}

    async with fake_executor(
        {
            "chart": ("chart.png", b"png-bytes", "image/png"),
            "file": ("data.csv", b"value\n42", "text/csv"),
            "plot": ("plot.json", b'{"data": [{"y": [1, 2]}]}', "application/json"),
        }
    ) as executor:
        settings = Settings(code_executor_url=executor, view_signing_key="views")
        # The panel validator's browser draws the chart's picture.
        monkeypatch.setattr(
            "wotbot.agent_api.outputs.plotly_preview", AsyncMock(return_value=b"chart-picture")
        )
        async with running(graph_for(node), settings=settings) as runtime:
            runtime.owner = owner
            admitted = await runtime.admit(owner, request())
            await finish(runtime, admitted.task)
            collector = ArtifactCollector(
                settings=settings,
                owner=owner,
                task_id=admitted.task.id,
            )
            outputs = await collector.record_tool_result(
                "run_code",
                {
                    "artifacts": [
                        {"id": "chart", "kind": "image"},
                        {"id": "file", "kind": "file"},
                        {"id": "plot", "kind": "plotly"},
                    ]
                },
                "export",
            )
            assistant = install_assistant(runtime, monkeypatch, owner)
            artifact_get = AsyncMock(wraps=assistant.artifact_store.get)
            monkeypatch.setattr(assistant.artifact_store, "get", artifact_get)
            image_result = await call(assistant, "artifact_get", artifactId=outputs[0].artifact_id)
            assert any(part.type == "image" for part in image_result.content), image_result
            assert artifact_get.await_count == 1  # The inline preview reuses the loaded record.
            assert image_result.structured_content["viewUrl"].startswith(
                "http://localhost:3000/v/wbv_"
            )
            chart = await call(assistant, "artifact_get", artifactId=outputs[2].artifact_id)
            assert "viewUrl" in chart.structured_content
            assert "previewPng" not in chart.structured_content
            assert [
                base64.b64decode(part.data) for part in chart.content if part.type == "image"
            ] == [b"chart-picture"]
            csv = await call(assistant, "artifact_get", artifactId=outputs[1].artifact_id)
            assert "viewUrl" not in csv.structured_content
            first = image_result.structured_content["downloadUrl"]
            second = (
                await call(assistant, "artifact_get", artifactId=outputs[0].artifact_id)
            ).structured_content["downloadUrl"]
            assert first != second and "/agent/artifacts/" in first
            app = FastAPI()
            install_downloads(app, settings)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as http:
                assert (await http.get(first)).content == b"png-bytes"
                assert (await http.head(first)).status_code == 200
                assert (
                    await http.get(first.replace("/agent/artifacts/", "/a2a/artifacts/"))
                ).status_code == 200
                with get_session_factory()() as session:
                    session.get(AgentArtifactRecord, outputs[0].artifact_id).expires_at = (
                        utc_now() - timedelta(seconds=1)
                    )
                    session.commit()
                assert (await http.get(first)).status_code == 410
            assert (
                await call(assistant, "artifact_get", artifactId=outputs[0].artifact_id)
            ).is_error
            monkeypatch.setattr("wotbot.mcp.server.request_user", lambda: principal(other))
            assert (
                await call(assistant, "artifact_get", artifactId=outputs[1].artifact_id)
            ).is_error


async def test_artifact_pages_and_task_snapshots_use_one_metadata_query(environment, monkeypatch):
    from contextlib import contextmanager

    from sqlalchemy import event

    from wotbot.agent_api.models import AgentArtifactRecord
    from wotbot.agent_api.types import Artifact
    from wotbot.core.database import get_sqlalchemy_engine

    owner, _, other, *_ = environment
    engine = get_sqlalchemy_engine()

    @contextmanager
    def artifact_queries():
        queries = []

        def count(connection, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("SELECT") and "a2a_artifacts" in statement:
                queries.append(statement)

        event.listen(engine, "before_cursor_execute", count)
        try:
            yield queries
        finally:
            event.remove(engine, "before_cursor_execute", count)

    async def node(state):
        return {"messages": [AIMessage(content="done")]}

    async with running(graph_for(node)) as runtime:
        runtime.owner = owner
        tasks = []
        for _ in range(2):
            admitted = await runtime.admit(owner, request())
            await finish(runtime, admitted.task)
            tasks.append(runtime.service.store.get(owner, admitted.task.id))
        identifiers = [str(uuid4()) for _ in range(53)]
        now = utc_now()
        with get_session_factory()() as session:
            for index, identifier in enumerate(identifiers):
                task = tasks[index % 2]
                artifact = Artifact(artifact_id=identifier, name=f"Output {index}")
                task.artifacts.append(artifact)
                session.add(
                    AgentArtifactRecord(
                        id=identifier,
                        task_id=task.id,
                        owner=owner,
                        name=artifact.name,
                        media_type="application/json",
                        artifact_metadata={"artifact": artifact.json()},
                        created_at=now,
                        expires_at=now + timedelta(days=1) if index else now - timedelta(days=1),
                    )
                )
            foreign, missing = str(uuid4()), str(uuid4())
            session.add(
                AgentArtifactRecord(
                    id=foreign,
                    task_id=tasks[0].id,
                    owner=other,
                    name="Foreign private output",
                    media_type="application/json",
                    artifact_metadata={"private": True},
                    created_at=now,
                )
            )
            session.commit()
        tasks[0].artifacts.extend([Artifact(artifact_id=foreign), Artifact(artifact_id=missing)])
        for task in tasks:
            runtime.service.store.save(owner, task)
        assistant = install_assistant(runtime, monkeypatch, owner)
        with artifact_queries() as queries:
            first = (await call(assistant, "artifact_list")).structured_content
        assert len(queries) == 1 and len(first["artifacts"]) == 50
        with artifact_queries() as queries:
            second = (
                await call(assistant, "artifact_list", cursor=first["nextCursor"])
            ).structured_content
        assert len(queries) == 1 and second["nextCursor"] is None
        listed = first["artifacts"] + second["artifacts"]
        # Equal timestamps must still page without skipping or repeating artifacts.
        assert [item["artifactId"] for item in listed] == sorted(identifiers, reverse=True)
        assert next(item for item in listed if item["artifactId"] == identifiers[0])["expired"]
        with artifact_queries() as queries:
            snapshot = (await call(assistant, "task_get", taskId=tasks[0].id)).structured_content
        assert len(queries) == 1
        errors = {a["artifactId"]: a.get("error") for a in snapshot["artifacts"]}
        assert errors[foreign] == errors[missing] == "Artifact not found"
        assert errors[identifiers[0]] == "Artifact has expired"
        with artifact_queries() as queries:
            snapshots = (await call(assistant, "task_list")).structured_content["tasks"]
        assert len(queries) == 1 and len(snapshots) == 2
        assert "Foreign private output" not in str(snapshots)


async def test_credential_pause_survives_restart_and_cancel(environment, monkeypatch):
    owner = environment[0]
    actions = []

    async def device(state):
        value = int(state["messages"][-1].content)
        answer = interrupt({"kind": "credential", "status": "credential_required"})
        if answer.get("status") != "credential_saved":
            return {"messages": [AIMessage(content="Credentials were not provided")]}
        actions.append(value)
        return {"messages": [AIMessage(content="Written")]}

    graph = graph_for(device)
    async with running(graph) as runtime:
        assistant = install_assistant(runtime, monkeypatch, owner)
        paused = (
            await call(assistant, "ask_wotbot", requestId="credential-pause", message="10")
        ).structured_content
        assert paused["status"] == "auth_required" and not actions, paused
    async with running(graph) as runtime:
        assistant = install_assistant(runtime, monkeypatch, owner)
        snapshot = (await call(assistant, "task_get", taskId=paused["taskId"])).structured_content
        assert snapshot["status"] == "auth_required"
        response = await call(
            assistant,
            "task_resume",
            taskId=paused["taskId"],
            requestId="credentials-added",
            replies=reply(snapshot, {"status": "credential_saved"}),
        )
        assert response.structured_content["status"] == "completed", response
        assert actions == [10]
        # A suspended task can also be cancelled without running the device call.
        another = (
            await call(
                assistant,
                "ask_wotbot",
                requestId="cancel-pause",
                contextId=paused["contextId"],
                message="20",
            )
        ).structured_content
        assert another["status"] == "auth_required", another
        # One task at a time per context, so a new request waits for the pause to end.
        assert (
            await call(
                assistant,
                "ask_wotbot",
                requestId="too-early",
                contextId=paused["contextId"],
                message="25",
            )
        ).is_error
        cancelled = await call(assistant, "task_cancel", taskId=another["taskId"])
        assert cancelled.structured_content["status"] == "canceled"
        followup = (
            await call(
                assistant,
                "ask_wotbot",
                requestId="after-cancel",
                contextId=paused["contextId"],
                message="30",
            )
        ).structured_content
        declined = await call(
            assistant,
            "task_resume",
            taskId=followup["taskId"],
            requestId="credentials-declined",
            replies=reply(followup, {"status": "cancelled"}),
        )
        assert declined.structured_content["status"] == "completed", declined
        assert actions == [10]


async def test_tool_catalog_paginates_after_future_additions(environment, monkeypatch):
    from types import SimpleNamespace

    from mcp.shared.exceptions import MCPError
    from mcp.types import Tool

    owner, _, other, *_ = environment
    monkeypatch.setattr("wotbot.mcp.server.request_user", lambda: principal(owner))
    assistant = MCPToolRuntime(get_runtime=lambda: None, settings=Settings())
    for number in range(65):
        name = f"future.tool.{number}"
        assistant.tools[name] = Tool(name=name, input_schema={"type": "object"})
    names, cursor = [], None
    first_cursor = None
    for _ in range(5):
        page = await assistant._list_tools(None, SimpleNamespace(cursor=cursor))
        assert len(page.tools) <= 50
        names.extend(tool.name for tool in page.tools)
        cursor = page.next_cursor
        first_cursor = first_cursor or cursor
        if not cursor:
            break
    assert set(names) == {t.name for t in assistant._visible_tools(principal(owner))} and len(
        names
    ) == len(set(names))
    monkeypatch.setattr("wotbot.mcp.server.request_user", lambda: principal(other))
    with pytest.raises(MCPError):
        await assistant._list_tools(None, SimpleNamespace(cursor=first_cursor))
