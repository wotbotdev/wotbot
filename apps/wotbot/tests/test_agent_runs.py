"""The shared run lifecycle behind A2A and MCP: streaming, cancelling,
concurrent runs, interrupts and repairing a turn that did not finish."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, TypedDict

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    ToolMessage,
)
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import interrupt

from wotbot.core.agent_runs import RunRegistry, _interrupted_turn_updates, stream_run_events


def _noop_sync(*_args, **_kwargs):
    return None


@pytest.fixture
def anyio_backend():
    return "asyncio"


class _State(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


def _build_graph(*, fail: bool = False, slow: bool = False):
    model = GenericFakeChatModel(messages=iter([AIMessage(content="hello world")]))

    async def node(state: _State) -> dict[str, Any]:
        if fail:
            raise RuntimeError("boom")
        if slow:
            await asyncio.sleep(30)
        chunks = [chunk async for chunk in model.astream(state["messages"])]
        merged = chunks[0]
        for chunk in chunks[1:]:
            merged = merged + chunk
        return {"messages": [merged]}

    graph = StateGraph(_State)
    graph.add_node("respond", node)
    graph.add_edge(START, "respond")
    return graph.compile(checkpointer=InMemorySaver())


def _event(event) -> tuple[str, Any]:
    if event.mode == "error":
        return "error", {"name": type(event.payload).__name__, "message": str(event.payload)}
    return event.mode, event.payload


async def _collect(graph, **kwargs) -> list[tuple[str, Any]]:
    registry = RunRegistry()
    return [
        _event(event)
        async for event in stream_run_events(
            graph=graph,
            registry=registry,
            thread_id="t1",
            input_data={"messages": [("human", "hi")]},
            context=None,
            command=None,
            sync_thread=_noop_sync,
            **kwargs,
        )
    ]


@pytest.mark.anyio
async def test_stream_emits_values_updates_and_messages():
    events = await _collect(_build_graph())
    names = {name for name, _ in events}
    assert "values" in names
    assert "updates" in names
    assert "messages" in names


@pytest.mark.anyio
async def test_values_payload_carries_full_state():
    events = await _collect(_build_graph())
    values = [data for name, data in events if name == "values"]
    assert values
    assert "messages" in values[-1]


@pytest.mark.anyio
async def test_graph_failure_emits_terminal_error_frame():
    events = await _collect(_build_graph(fail=True))
    errors = [data for name, data in events if name == "error"]
    assert len(errors) == 1
    assert errors[0]["name"] == "RuntimeError"
    assert errors[0]["message"] == "boom"


@pytest.mark.anyio
async def test_graph_failure_repairs_checkpoint_before_error_is_exposed():
    graph = _build_graph(fail=True)
    registry = RunRegistry()
    frames = stream_run_events(
        graph=graph,
        registry=registry,
        thread_id="t-error-order",
        input_data={"messages": [("human", "hi")]},
        context=None,
        command=None,
        sync_thread=_noop_sync,
    )

    async for frame in frames:
        if frame.mode == "error":
            messages = (
                await graph.aget_state({"configurable": {"thread_id": "t-error-order"}})
            ).values["messages"]
            assert isinstance(messages[-1], AIMessage)
            assert "interrupted" in messages[-1].content
            break
    else:
        pytest.fail("expected an error event")


@pytest.mark.anyio
async def test_cancel_stops_an_in_flight_run():
    registry = RunRegistry()
    graph = _build_graph(slow=True)
    frames = stream_run_events(
        graph=graph,
        registry=registry,
        thread_id="t1",
        input_data={"messages": [("human", "hi")]},
        context=None,
        command=None,
        sync_thread=_noop_sync,
    )

    collected: list[Any] = []

    async def drain() -> None:
        async for frame in frames:
            collected.append(frame)

    task = asyncio.create_task(drain())
    await asyncio.sleep(0.1)
    assert registry.cancel("t1") is True
    await asyncio.wait_for(task, timeout=5)

    messages = (await graph.aget_state({"configurable": {"thread_id": "t1"}})).values["messages"]
    assert isinstance(messages[-1], AIMessage)
    assert "interrupted" in messages[-1].content


@pytest.mark.anyio
async def test_second_run_is_rejected_without_replacing_cancel_target():
    registry = RunRegistry()
    graph = _build_graph(slow=True)
    first_frames = stream_run_events(
        graph=graph,
        registry=registry,
        thread_id="t-concurrent",
        input_data={"messages": [("human", "first")]},
        context=None,
        command=None,
        sync_thread=_noop_sync,
    )

    async def drain_first() -> None:
        async for _frame in first_frames:
            pass

    first_task = asyncio.create_task(drain_first())
    await asyncio.sleep(0.1)

    second_events = [
        _event(frame)
        async for frame in stream_run_events(
            graph=graph,
            registry=registry,
            thread_id="t-concurrent",
            input_data={"messages": [("human", "second")]},
            context=None,
            command=None,
            sync_thread=_noop_sync,
        )
    ]

    assert second_events == [
        (
            "error",
            {
                "message": "A response is already running for this thread.",
                "name": "RuntimeError",
            },
        )
    ]
    assert registry.cancel("t-concurrent") is True
    await asyncio.wait_for(first_task, timeout=5)
    assert registry._thread_locks == {}


@pytest.mark.anyio
async def test_failed_run_repairs_dangling_human_turn():
    graph = _build_graph(fail=True)

    events = await _collect(graph)

    assert any(name == "error" for name, _ in events)
    messages = (await graph.aget_state({"configurable": {"thread_id": "t1"}})).values["messages"]
    assert isinstance(messages[-1], AIMessage)
    assert "interrupted" in messages[-1].content


@pytest.mark.anyio
async def test_completed_run_syncs_thread_title():
    graph = _build_graph()
    synced: list[tuple[str, str | None]] = []

    def sync(thread_id: str, *, suggested_title: str | None = None):
        synced.append((thread_id, suggested_title))

    frames = [
        frame
        async for frame in stream_run_events(
            graph=graph,
            registry=RunRegistry(),
            thread_id="t-title",
            input_data={"messages": [("human", "Name this thread")]},
            context=None,
            command=None,
            sync_thread=sync,
        )
    ]

    assert frames
    assert synced == [("t-title", "Name this thread")]


@pytest.mark.anyio
async def test_resume_command_preserves_pending_interrupt():
    async def approve(_state: _State) -> dict[str, Any]:
        answer = interrupt({"kind": "source_registration"})
        return {"messages": [AIMessage(content=f"registered {answer['source_id']}")]}

    builder = StateGraph(_State)
    builder.add_node("approve", approve)
    builder.add_edge(START, "approve")
    graph = builder.compile(checkpointer=InMemorySaver())
    registry = RunRegistry()
    thread_id = "t-source-registration"

    first_events = [
        _event(frame)
        async for frame in stream_run_events(
            graph=graph,
            registry=registry,
            thread_id=thread_id,
            input_data={"messages": [("human", "register it")]},
            context=None,
            command=None,
            sync_thread=_noop_sync,
        )
    ]
    assert any(name == "updates" for name, _ in first_events)

    second_events = [
        _event(frame)
        async for frame in stream_run_events(
            graph=graph,
            registry=registry,
            thread_id=thread_id,
            input_data=None,
            context=None,
            command={
                "resume": {
                    "status": "source_registered",
                    "source_id": "source-openapi",
                }
            },
            sync_thread=_noop_sync,
        )
    ]

    assert not any(name == "error" for name, _ in second_events)
    messages = (await graph.aget_state({"configurable": {"thread_id": thread_id}})).values[
        "messages"
    ]
    assert messages[-1].content == "registered source-openapi"
    assert all("interrupted before it finished" not in message.content for message in messages)


def test_cancel_is_false_when_no_run_is_active():
    registry = RunRegistry()
    assert registry.cancel("nope") is False
    assert registry.is_running("nope") is False


@pytest.mark.anyio
async def test_cancel_and_wait_finishes_run_cleanup_before_returning():
    registry = RunRegistry()
    graph = _build_graph(slow=True)
    frames = stream_run_events(
        graph=graph,
        registry=registry,
        thread_id="t-delete",
        input_data={"messages": [("human", "hi")]},
        context=None,
        command=None,
        sync_thread=_noop_sync,
    )

    async def drain() -> None:
        async for _frame in frames:
            pass

    drain_task = asyncio.create_task(drain())
    await asyncio.sleep(0.1)
    assert registry.is_running("t-delete") is True
    assert await registry.cancel_and_wait("t-delete") is True
    await asyncio.wait_for(drain_task, timeout=5)

    assert registry.is_running("t-delete") is False
    messages = (await graph.aget_state({"configurable": {"thread_id": "t-delete"}})).values[
        "messages"
    ]
    assert isinstance(messages[-1], AIMessage)
    assert "interrupted" in messages[-1].content


def _tool_call(call_id: str, name: str = "run_code") -> dict[str, Any]:
    return {"id": call_id, "name": name, "args": {}}


def test_unfinished_turn_ending_on_a_tool_result_is_closed():
    """Tools ran but the final answer never arrived."""
    updates = _interrupted_turn_updates(
        [
            HumanMessage(content="go", id="h1"),
            AIMessage(content="", tool_calls=[_tool_call("c1")], id="a1"),
            ToolMessage(content='{"ok":1}', tool_call_id="c1", id="t1"),
        ]
    )

    assert [type(message) for message in updates] == [AIMessage]
    assert "interrupted" in updates[0].content


def test_unanswered_tool_calls_are_paired_before_the_turn_is_closed():
    """Stopped between the model and the tool node, so the calls have no results.

    Without the stand-in results the UI derives "still executing" from the
    missing result and shows a spinner on every reload.
    """
    updates = _interrupted_turn_updates(
        [
            HumanMessage(content="go", id="h1"),
            AIMessage(
                content="",
                tool_calls=[_tool_call("c1"), _tool_call("c2")],
                id="a1",
            ),
        ]
    )

    assert [type(message) for message in updates] == [
        ToolMessage,
        ToolMessage,
        AIMessage,
    ]
    assert [message.tool_call_id for message in updates[:2]] == ["c1", "c2"]
    assert all("stopped" in message.content for message in updates[:2])


def test_only_unresolved_tool_calls_are_paired():
    updates = _interrupted_turn_updates(
        [
            HumanMessage(content="go", id="h1"),
            AIMessage(
                content="",
                tool_calls=[_tool_call("c1"), _tool_call("c2")],
                id="a1",
            ),
            ToolMessage(content='{"ok":1}', tool_call_id="c1", id="t1"),
        ]
    )

    tool_updates = [m for m in updates if isinstance(m, ToolMessage)]
    assert [m.tool_call_id for m in tool_updates] == ["c2"]


def test_a_closed_turn_needs_no_repair():
    """Keeps the proactive and reactive callers from doubling up."""
    assert (
        _interrupted_turn_updates(
            [
                HumanMessage(content="go", id="h1"),
                AIMessage(content="", tool_calls=[_tool_call("c1")], id="a1"),
                ToolMessage(content='{"ok":1}', tool_call_id="c1", id="t1"),
                AIMessage(content="all done", id="a2"),
            ]
        )
        == []
    )


def test_partial_text_is_preserved_over_the_generic_notice():
    updates = _interrupted_turn_updates(
        [HumanMessage(content="go", id="h1")],
        partial_text="  half an answer  ",
    )
    assert updates[0].content == "half an answer"


def test_a_thread_with_no_user_turn_is_left_alone():
    assert _interrupted_turn_updates([]) == []
    assert _interrupted_turn_updates([AIMessage(content="hi", id="a1")]) == []
