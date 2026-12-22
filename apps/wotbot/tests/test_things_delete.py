"""The agent deletes a Thing only after the user confirmed exactly that one."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.types import Command

from wotbot.agent.tools.wot_registry import things_delete
from wotbot.agent_api.interrupts import describe_interrupt

PUMP, WEIR = "urn:pump", "urn:weir"


@pytest.mark.parametrize(
    ("answers", "deleted"),
    [
        ([True, True], {PUMP, WEIR}),
        ([True, False], {PUMP}),
        ([False, True], {WEIR}),
        ([False, False], set()),
    ],
)
def test_each_thing_is_deleted_only_with_its_own_confirmation(answers, deleted):
    catalog = {PUMP, WEIR}

    async def get(thing_id):
        return SimpleNamespace(origin_kind="discovery") if thing_id in catalog else None

    async def run_with_session(callback):
        callback(None)

    def write_service(_session):
        return SimpleNamespace(delete=catalog.discard)

    calls = [
        {"name": "things_delete", "args": {"thing_id": thing_id}, "id": thing_id}
        for thing_id in (PUMP, WEIR)
    ]
    builder = StateGraph(MessagesState)
    builder.add_node("tools", ToolNode([things_delete]))
    builder.add_edge(START, "tools")
    builder.add_edge("tools", END)
    graph = builder.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "chat"}}

    async def run():
        await graph.ainvoke({"messages": [AIMessage(content="", tool_calls=calls)]}, config)
        assert catalog == {PUMP, WEIR}
        for thing_id, approved in zip((PUMP, WEIR), answers, strict=True):
            [paused] = (await graph.aget_state(config)).interrupts
            request = describe_interrupt(paused)
            assert request["kind"] == "confirmation"
            assert thing_id in request["explanation"]
            await graph.ainvoke(Command(resume={paused.id: {"approved": approved}}), config)
        assert not (await graph.aget_state(config)).interrupts

    module = "wotbot.agent.tools.wot_registry"
    with (
        patch(f"{module}._get_thing_record", new=AsyncMock(side_effect=get)),
        patch(f"{module}._run_with_session", new=run_with_session),
        patch(f"{module}.ThingCatalogWriteService", new=write_service),
    ):
        asyncio.run(run())
    assert {PUMP, WEIR} - catalog == deleted
