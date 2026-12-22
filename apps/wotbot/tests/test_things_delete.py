"""The agent deletes a Thing only after the user confirmed exactly that one."""

import asyncio
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, ToolRuntime
from langgraph.types import Command

from wotbot.agent.builder import build_graph
from wotbot.agent.nodes import IntentClassification
from wotbot.agent.tools.wot_registry import things_delete
from wotbot.agent_api.interrupts import describe_interrupt

pytestmark = pytest.mark.usefixtures("no_tenant_guidance")

PUMP, WEIR = "urn:pump", "urn:weir"
DELETIONS = [
    {"name": "things_delete", "args": {"thing_id": thing_id}, "id": thing_id}
    for thing_id in (PUMP, WEIR)
]
CONFIG = {"configurable": {"thread_id": "chat"}}
ANSWERS = pytest.mark.parametrize("answers", [(a, b) for a in (True, False) for b in (True, False)])


@pytest.fixture
def catalog():
    things = {PUMP, WEIR}

    async def get(thing_id):
        return SimpleNamespace(origin_kind="discovery") if thing_id in things else None

    async def run_with_session(callback):
        callback(None)

    def write_service(_session):
        return SimpleNamespace(delete=things.discard)

    module = "wotbot.agent.tools.wot_registry"
    with ExitStack() as stack:
        stack.enter_context(patch(f"{module}._get_thing_record", new=AsyncMock(side_effect=get)))
        stack.enter_context(patch(f"{module}._run_with_session", new=run_with_session))
        stack.enter_context(patch(f"{module}.ThingCatalogWriteService", new=write_service))
        yield things


class _Model:
    """Asks for all calls in one step of the things branch, then finishes."""

    def __init__(self, calls):
        self._calls = calls
        self.steps = []

    def with_structured_output(self, _schema):
        return SimpleNamespace(ainvoke=self._classify)

    async def _classify(self, *_args, **_kwargs):
        return IntentClassification(intent="things")

    def bind_tools(self, tools, **_kwargs):
        branch = "analysis" if "run_code" in {tool.name for tool in tools} else "things"
        return SimpleNamespace(ainvoke=lambda messages: self._answer(branch, messages))

    async def _answer(self, branch, _messages):
        self.steps.append(branch)
        calls = self._calls if len(self.steps) == 1 else []
        return AIMessage(content="" if calls else "Done", tool_calls=calls)


def _graph(model, doses, *, handoff=False, extra_tools=()):
    @tool
    async def wot_invoke_action() -> str:
        """Give one dose."""
        doses.append(1)
        return "given"

    @tool
    async def run_code() -> str:
        """Marks the analysis branch."""
        return ""

    @tool
    async def get_current_time() -> str:
        """Every branch needs it."""
        return "now"

    return build_graph(
        llm=model,
        registry_tools=[things_delete, wot_invoke_action, *extra_tools],
        local_tools=[run_code, get_current_time],
        max_tokens=4000,
        checkpointer=InMemorySaver(),
        handoff_enabled=handoff,
    )


def _dose(call_id="dose"):
    return {"name": "wot_invoke_action", "args": {}, "id": call_id}


@ANSWERS
@pytest.mark.parametrize("handoff", [False, True])
def test_a_confirmation_repeats_nothing_and_reports_what_happened(catalog, answers, handoff):
    model, doses = _Model([_dose(), *DELETIONS]), []
    graph = _graph(model, doses, handoff=handoff)

    async def run():
        await graph.ainvoke({"messages": [HumanMessage(content="Go")]}, CONFIG)
        assert catalog == {PUMP, WEIR}
        paused = (await graph.aget_state(CONFIG)).interrupts
        requests = [describe_interrupt(one) for one in paused]
        assert [request["kind"] for request in requests] == ["confirmation"] * 2
        replies = {
            request["requestId"]: {"approved": approved}
            for request, approved in zip(requests, answers, strict=True)
        }
        for thing_id, request in zip((PUMP, WEIR), requests, strict=True):
            assert thing_id in request["explanation"]
        return await graph.ainvoke(Command(resume=replies), CONFIG)

    result = asyncio.run(run())
    assert len(doses) == 1
    assert catalog == {t for t, yes in zip((PUMP, WEIR), answers, strict=True) if not yes}
    told = [m.text for m in result["messages"] if isinstance(m, ToolMessage)]
    assert told[0] == "given"
    for text, approved in zip(told[1:], answers, strict=True):
        assert f'"status": "{"deleted" if approved else "cancelled"}"' in text
    # The model goes on once, with all results.
    assert model.steps == ["things", "things"]
    assert result["messages"][-1].text == "Done"


def test_a_handoff_beside_another_call_happens_once(catalog):
    route = {"name": "route_to", "args": {"intent": "analysis"}, "id": "route"}
    model, doses = _Model([_dose(), route]), []
    graph = _graph(model, doses, handoff=True)
    result = asyncio.run(graph.ainvoke({"messages": [HumanMessage(content="Go")]}, CONFIG))
    assert model.steps == ["things", "analysis"]
    assert len(doses) == 1
    assert result.get("next") is None


def test_each_of_several_calls_can_read_the_chat(catalog):
    """As create_web_interface does, to count its attempts."""

    @tool
    async def things_get(runtime: ToolRuntime) -> str:
        """Tell what the user wrote."""
        return runtime.state["messages"][0].text

    calls = [{"name": "things_get", "args": {}, "id": call_id} for call_id in ("a", "b")]
    graph = _graph(_Model(calls), [], extra_tools=[things_get])
    result = asyncio.run(graph.ainvoke({"messages": [HumanMessage(content="Go")]}, CONFIG))
    assert [m.text for m in result["messages"] if isinstance(m, ToolMessage)] == ["Go", "Go"]


@ANSWERS
def test_answers_are_not_mixed_up_when_all_calls_share_one_task(catalog, answers):
    builder = StateGraph(MessagesState)
    builder.add_node("tools", ToolNode([things_delete]))
    builder.add_edge(START, "tools")
    builder.add_edge("tools", END)
    graph = builder.compile(checkpointer=InMemorySaver())

    async def run():
        await graph.ainvoke({"messages": [AIMessage(content="", tool_calls=DELETIONS)]}, CONFIG)
        for thing_id, approved in zip((PUMP, WEIR), answers, strict=True):
            [paused] = (await graph.aget_state(CONFIG)).interrupts
            assert thing_id in describe_interrupt(paused)["explanation"]
            await graph.ainvoke(Command(resume={paused.id: {"approved": approved}}), CONFIG)

    asyncio.run(run())
    assert catalog == {t for t, yes in zip((PUMP, WEIR), answers, strict=True) if not yes}
