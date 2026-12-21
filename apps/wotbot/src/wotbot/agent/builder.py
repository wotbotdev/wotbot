"""LangGraph assembly for the WoTBot agent."""

from typing import Any

from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from wotbot.agent.device_interactions import make_device_interaction_summary_node
from wotbot.agent.intents import INTENTS
from wotbot.agent.nodes import (
    WotbotState,
    make_analysis_node,
    make_dispatch_node,
    make_router_node,
    make_things_node,
    make_virtual_things_node,
)
from wotbot.agent.prompts import HANDOFF_PROMPT
from wotbot.agent.tool_groups import group_local_tools, partition_registry_tools
from wotbot.agent.tools.route_to import make_route_to_tool
from wotbot.core.settings import ReasoningEffortSettings


def _agent_prompt_extra(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    return f"\n\n## Deployment-specific guidance\n{value}\n"


def _tool_error_message(error: Exception) -> str:
    return f"Tool error: {error}"


def _after_tool_node(next_node: str, *, handoff_node: str | None = None):
    def route(state: WotbotState):
        if handoff_node is not None and state.get("next"):
            return handoff_node
        return next_node

    return route


def _add_action_branch(
    graph: StateGraph,
    *,
    llm_node: str,
    tools_node: str,
    llm_factory,
    llm: ChatOpenAI,
    tools: list[Any],
    max_tokens: int,
    action_branch_end: str,
    handoff_node: str | None,
    parallel_tool_calls: bool,
    handoff_note: str,
    reasoning_effort: ReasoningEffortSettings | None,
    response_instructions: str,
) -> None:
    graph.add_node(
        llm_node,
        llm_factory(
            llm,
            tools,
            max_tokens,
            parallel_tool_calls=parallel_tool_calls,
            handoff_note=handoff_note,
            reasoning_effort=reasoning_effort,
            response_instructions=response_instructions,
        ),
    )
    graph.add_conditional_edges(
        llm_node,
        tools_condition,
        {
            "tools": tools_node,
            END: action_branch_end,
        },
    )
    after_tool_targets = {llm_node: llm_node, END: END}
    if handoff_node is not None:
        after_tool_targets[handoff_node] = handoff_node
    # LangGraph identifies a pending interrupt by its original node. Only
    # persisted checkpoints can enter these aliases, never a new tool call.
    aliases = ("control_tools", "discovery_tools") if tools_node == "things_tools" else ()
    tool_runner = ToolNode(tools, handle_tool_errors=_tool_error_message)
    for name in (tools_node, *aliases):
        graph.add_node(name, tool_runner)
        graph.add_conditional_edges(
            name,
            _after_tool_node(llm_node, handoff_node=handoff_node),
            after_tool_targets,
        )


def build_graph(
    llm: ChatOpenAI,
    registry_tools: list[Any],
    local_tools: list[Any],
    max_tokens: int,
    checkpointer=None,
    parallel_tool_calls: bool = True,
    handoff_enabled: bool = False,
    reasoning_effort: ReasoningEffortSettings | None = None,
    agent_system_prompt_extra: str = "",
):
    """Build and compile the wotbot agent StateGraph."""
    registry_tool_groups = partition_registry_tools(registry_tools)
    local_tool_groups = group_local_tools(local_tools)
    response_instructions = _agent_prompt_extra(agent_system_prompt_extra)

    web_interface_tools = (
        [local_tool_groups.create_web_interface] if local_tool_groups.create_web_interface else []
    )
    things_tools = (
        registry_tool_groups.discovery_and_inspect
        + registry_tool_groups.runtime
        + local_tool_groups.external_discovery_tools
        + [local_tool_groups.get_current_time]
        + web_interface_tools
    )
    analysis_tools = (
        registry_tool_groups.discovery_and_inspect
        + registry_tool_groups.runtime_read
        + [local_tool_groups.run_code, local_tool_groups.get_current_time]
        + web_interface_tools
    )
    virtual_things_tools = (
        registry_tool_groups.discovery_and_inspect
        + registry_tool_groups.virtual_authoring_runtime
        + [local_tool_groups.get_current_time]
        + local_tool_groups.virtual_thing_tools
    )

    # When handoff is enabled, give the branches the route_to tool so they
    # can continue the turn in another branch, and a system-prompt note telling
    # them how. Off by default: the tool lists, prompts, and edges below stay
    # exactly as the single-branch graph.
    handoff_note = ""
    if handoff_enabled:
        things_tools = things_tools + [make_route_to_tool("things")]
        analysis_tools = analysis_tools + [make_route_to_tool("analysis")]
        virtual_things_tools = virtual_things_tools + [make_route_to_tool("virtual_things")]
        handoff_note = HANDOFF_PROMPT

    graph = StateGraph(WotbotState)

    graph.add_node("router", make_router_node(llm, max_tokens))
    graph.add_node("device_summary", make_device_interaction_summary_node())

    # Branches end at "dispatch" (which either continues into another
    # branch or falls through to device_summary) when handoff is enabled,
    # otherwise straight at "device_summary" as in the single-branch graph.
    action_branch_end = "device_summary"
    handoff_node = None
    if handoff_enabled:
        action_branch_end = "dispatch"
        handoff_node = "dispatch"
        graph.add_node(
            "dispatch",
            make_dispatch_node(
                {
                    "things": "things_llm",
                    "analysis": "analysis_llm",
                    "virtual_things": "virtual_things_llm",
                },
                finish_node="device_summary",
            ),
        )

    graph.add_edge(START, "router")

    for branch in (
        (
            "virtual_things_llm",
            "virtual_things_tools",
            make_virtual_things_node,
            virtual_things_tools,
        ),
        (
            "things_llm",
            "things_tools",
            make_things_node,
            things_tools,
        ),
        (
            "analysis_llm",
            "analysis_tools",
            make_analysis_node,
            analysis_tools,
        ),
    ):
        llm_node, tools_node, llm_factory, tools = branch
        _add_action_branch(
            graph,
            llm_node=llm_node,
            tools_node=tools_node,
            llm_factory=llm_factory,
            llm=llm,
            tools=tools,
            max_tokens=max_tokens,
            action_branch_end=action_branch_end,
            handoff_node=handoff_node,
            parallel_tool_calls=parallel_tool_calls,
            handoff_note=handoff_note,
            reasoning_effort=reasoning_effort,
            response_instructions=response_instructions,
        )

    graph.add_conditional_edges(
        "router",
        lambda state: state.get("intent", "analysis"),
        {intent.id: intent.entry for intent in INTENTS.values()},
    )

    graph.add_edge("device_summary", END)

    return graph.compile(checkpointer=checkpointer)
