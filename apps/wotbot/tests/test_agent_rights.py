"""The agent acts with the rights of whoever it acts for."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode

from wotbot.agent.builder import _tool_error_message
from wotbot.agent.nodes import _active_tools_for_config, _with_caller_context
from wotbot.agent.tool_access import TOOL_SCOPES, rights_note, tool_allowed
from wotbot.agent.tools import LOCAL_TOOLS, REGISTRY_TOOLS, wot_registry
from wotbot.agent.tools.ask_job_user import ask_job_user
from wotbot.agent.tools.get_current_time import get_current_time
from wotbot.agent.tools.route_to import make_route_to_tool
from wotbot.agent.tools.submit_job_record import submit_job_record
from wotbot.agent_api.catalog import PUBLIC_NAMES
from wotbot.agent_api.raw import build_raw_graph
from wotbot.auth import actor as actor_module
from wotbot.auth.actor import OPERATOR, Actor, actor_for, actor_for_caller, actor_scope
from wotbot.auth.models import User
from wotbot.catalog.sharing import ThingNotUsableError
from wotbot.clients.wot_runtime import WotRuntimeClient
from wotbot.core.scopes import API_KEY_SCOPES, ROLE_SCOPES
from wotbot.mcp.server import MCPToolRuntime, profile_tools
from wotbot.workers.livekit import worker

MEMBER = Actor(scopes=frozenset(ROLE_SCOPES["member"]), user_id="u-member")
ADMIN = Actor(scopes=frozenset(ROLE_SCOPES["admin"]), user_id="u-admin")
ALL_TOOLS = [
    *LOCAL_TOOLS,
    *REGISTRY_TOOLS,
    ask_job_user,
    submit_job_record,
    make_route_to_tool(),
]
# Offered to members; each call needs the Thing shared with them for use.
OPERATE = {"wot_invoke_action", "wot_write_property"}
CHANGES = {
    "things_upsert",
    "things_delete",
    "create_virtual_thing",
    "delete_virtual_thing",
    "sources_search",
    "discover_external",
    "onboard_candidate",
    "register_external_source",
}


def _call(name: str, args: dict | None = None) -> dict:
    return {"type": "tool_call", "id": "call-1", "name": name, "args": args or {}}


def test_every_agent_tool_has_an_access_rule() -> None:
    names = {tool.name for tool in ALL_TOOLS} | set(PUBLIC_NAMES)
    assert names - TOOL_SCOPES.keys() == set()
    assert {scope for scopes in TOOL_SCOPES.values() for scope in scopes} <= set(API_KEY_SCOPES)


def test_members_may_read_and_search_but_not_change_things_or_use_sources() -> None:
    allowed = {tool.name for tool in ALL_TOOLS if tool_allowed(tool.name, MEMBER)}
    assert {
        "things_search",
        "things_get",
        "wot_read_property",
        "run_code",
        "create_prompt_job",
        *OPERATE,
    } <= allowed
    assert allowed & CHANGES == set()
    assert all(tool_allowed(tool.name, ADMIN) for tool in ALL_TOOLS)


def test_runs_without_an_actor_and_unknown_tools_are_refused(monkeypatch) -> None:
    assert not tool_allowed("a_tool_nobody_registered", OPERATOR)

    monkeypatch.setattr(actor_module, "_unbound", None)
    assert not tool_allowed("get_current_time")
    result = get_current_time.invoke(_call("get_current_time"))
    assert result.status == "error"
    assert "not authorized" in result.content


def test_a_refused_call_does_nothing_and_says_why() -> None:
    runtime = SimpleNamespace(invoke_action=AsyncMock(return_value={"ok": True}))
    call = _call("wot_invoke_action", {"thing_id": "urn:lamp", "action_name": "toggle"})

    with patch.object(wot_registry, "_runtime_client", return_value=runtime):
        # Reading Things is not enough to operate them.
        with actor_scope(Actor(scopes=frozenset({"agent:invoke", "things:read"}))):
            refused = asyncio.run(wot_registry.wot_invoke_action.ainvoke(call))
        runtime.invoke_action.assert_not_called()
        assert refused.status == "error"
        assert "things:operate" in refused.content

        with actor_scope(ADMIN):
            asyncio.run(wot_registry.wot_invoke_action.ainvoke(call))
        runtime.invoke_action.assert_awaited_once()


def test_operating_a_thing_shared_only_to_view_is_refused_before_the_runtime() -> None:
    client = WotRuntimeClient(SimpleNamespace(wot_runtime_url="http://runtime.test"))
    view_only = ThingNotUsableError(
        "Thing 'urn:lamp' is shared with the person you act for to view"
    )
    # The agent's tool node, which hands tool errors to the model.
    graph = StateGraph(MessagesState)
    graph.add_node(
        "tools", ToolNode([wot_registry.wot_invoke_action], handle_tool_errors=_tool_error_message)
    )
    graph.add_edge(START, "tools")
    node = graph.compile()
    call = {
        "id": "call-1",
        "name": "wot_invoke_action",
        "args": {"thing_id": "urn:lamp", "action_name": "toggle"},
    }

    with (
        patch.object(wot_registry, "_runtime_client", return_value=client),
        patch.object(client, "_request", AsyncMock(return_value={"ok": True})) as request,
        patch("wotbot.clients.wot_runtime.require_usable_thing", side_effect=view_only),
        actor_scope(MEMBER),
    ):
        result = asyncio.run(node.ainvoke({"messages": [AIMessage(content="", tool_calls=[call])]}))
    request.assert_not_called()
    refused = result["messages"][-1]
    assert refused.status == "error"
    assert "to view" in refused.content


def test_the_model_is_only_offered_what_the_person_may_use() -> None:
    with actor_scope(MEMBER):
        offered = {tool.name for tool in _active_tools_for_config(ALL_TOOLS, None)}
    assert "things_search" in offered
    assert offered & CHANGES == set()

    with actor_scope(ADMIN):
        offered = {tool.name for tool in _active_tools_for_config(ALL_TOOLS, None)}
    assert CHANGES <= offered


@pytest.mark.usefixtures("no_tenant_guidance")
def test_the_model_is_told_what_the_person_may_not_do() -> None:
    messages = [SystemMessage(content="node prompt"), HumanMessage(content="switch it on")]

    with actor_scope(MEMBER):
        noted = asyncio.run(_with_caller_context(messages))
    assert noted[0] is messages[0]
    assert "shared with them for use" in noted[1].content
    assert noted[2:] == messages[1:]

    with actor_scope(ADMIN):
        assert rights_note() is None
        assert asyncio.run(_with_caller_context(messages)) == messages


def test_principals_act_with_their_own_scopes() -> None:
    key = User(
        user_id="key-owner",
        api_key_id="key-1",
        scopes=["agent:invoke", "things:read"],
        auth_type="api_key",
        account_id="u-1",
    )
    actor = actor_for(key)
    assert actor.scopes == {"agent:invoke", "things:read"}
    assert (actor.user_id, actor.api_key_id) == ("u-1", "key-1")
    assert actor_for_caller(key) == actor
    # The UI server's own internal key (no-login mode) acts for the operator.
    assert actor_for_caller(None) is OPERATOR


def test_raw_calls_check_rights_before_reaching_subscriptions() -> None:
    subscriptions = SimpleNamespace(
        TOOLS={"wot_subscribe_event"}, execute=AsyncMock(return_value={"ok": True})
    )
    graph = build_raw_graph(
        InMemorySaver(), subscriptions=subscriptions, tools={"wot_subscribe_event": None}
    )
    config = {
        "configurable": {
            "thread_id": "raw-1",
            "task_id": "task-1",
            "operation": {
                "kind": "raw",
                "name": "wot_subscribe_event",
                "arguments": {"thing_id": "urn:door", "event_name": "opened"},
            },
        }
    }

    with actor_scope(Actor(scopes=frozenset({"agent:invoke"}))):
        state = asyncio.run(graph.ainvoke({"messages": []}, config=config))
    subscriptions.execute.assert_not_called()
    assert "things:read" in state["raw_error"]


def test_raw_mcp_lists_only_the_tools_a_key_may_use() -> None:
    server = SimpleNamespace(tools=profile_tools("raw"))
    reader = User(user_id="k", api_key_id="k", scopes=list(ROLE_SCOPES["member"]))
    listed = {tool.name for tool in MCPToolRuntime._visible_tools(server, reader)}

    assert {"things_search", "task.get"} <= listed
    assert listed & CHANGES == set()
    assert len(
        MCPToolRuntime._visible_tools(server, User(user_id="k", scopes=list(API_KEY_SCOPES)))
    ) == len(server.tools)


def test_voice_sessions_act_for_the_thread_owner() -> None:
    owned = SimpleNamespace(kind="chat", tenant_id="alpha", owner_user_id="u-1")
    member = User(
        user_id="u-1", scopes=list(ROLE_SCOPES["member"]), account_id="u-1", tenant_id="alpha"
    )

    with (
        patch.object(worker, "get_thread_access", return_value=owned),
        patch.object(worker, "get_account_principal", return_value=member),
    ):
        tenant_id, actor = worker._thread_binding("t-1")
    assert tenant_id == "alpha"
    assert actor == actor_for(member)

    # A deactivated or deleted owner gets no session.
    with (
        patch.object(worker, "get_thread_access", return_value=owned),
        patch.object(worker, "get_account_principal", return_value=None),
    ):
        assert worker._thread_binding("t-1") == ("alpha", None)

    # Threads without an owner are only reachable with the UI's internal key.
    unowned = SimpleNamespace(kind="chat", tenant_id="default", owner_user_id=None)
    with patch.object(worker, "get_thread_access", return_value=unowned):
        assert worker._thread_binding("t-2") == ("default", OPERATOR)

        assert worker._thread_binding("t-2", sign_in_enabled=True) == ("default", None)

    # A delayed dispatch for a deleted thread must never gain operator rights.
    with patch.object(worker, "get_thread_access", return_value=None):
        assert worker._thread_binding("t-3", sign_in_enabled=True) == ("default", None)
        assert worker._thread_binding("t-3") == ("default", None)
    with patch.object(worker, "get_thread_access", return_value=SimpleNamespace(kind="mcp_raw")):
        assert worker._thread_binding("t-4") == ("default", None)
