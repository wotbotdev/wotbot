"""Node helpers for the WoTBot agent graph."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, NotRequired, Optional, cast

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
    trim_messages,
)
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.runnables import RunnableConfig
from langchain_openai import ChatOpenAI
from langgraph.graph import END, MessagesState
from langgraph.types import Command
from pydantic import BaseModel, Field

from wotbot.agent.intents import IntentId
from wotbot.agent.prompts import (
    ANALYSIS_PROMPT,
    ROUTER_PROMPT,
    THINGS_PROMPT,
    VIRTUAL_THINGS_PROMPT,
)
from wotbot.agent.prompts.things import LOCAL_THINGS_PROMPT
from wotbot.agent.tool_access import features_note, rights_note, tool_allowed
from wotbot.core.time import utc_now
from wotbot.tenants.policy import refresh as refresh_policy
from wotbot.tenants.prompting import tenant_guidance

logger = logging.getLogger(__name__)

# A run tagged "nostream" still executes, but LangGraph omits its tokens from
# "messages" stream mode. This keeps internal classification calls out of the
# user-visible answer stream.
NOSTREAM_TAG = "nostream"


class WotbotState(MessagesState):
    intent: str
    # Set by the route_to handoff tool to request continuation in another
    # branch; consumed and cleared by the dispatch node. Absent/None means the
    # turn ends normally. Only used when agent_handoff_enabled is set.
    next: NotRequired[str | None]


class IntentClassification(BaseModel):
    intent: IntentId = Field(description="The classified intent")


def _saved_data(result: dict[str, Any]) -> dict[str, dict[str, str]]:
    """What the conversation can load again. Names and types come from executed code."""
    entries = result.get("saved_data")
    deadline = result.get("saved_data_until")
    if (
        not isinstance(entries, dict)
        or type(deadline) not in (int, float)
        or deadline <= utc_now().timestamp()
    ):
        return {}
    public = {}
    for name, entry in entries.items():
        if (
            len(name) <= 48
            and name.isidentifier()
            and not name.startswith("_")
            and isinstance(entry, dict)
            and isinstance(entry.get("type"), str)
            and all(type(entry.get(key)) in (int, float) for key in ("saved_at", "data_from"))
        ):
            public[name] = {
                "type": entry["type"][:64],
                "saved_at": _utc_minute(entry["saved_at"]),
                "data_from": _utc_minute(entry["data_from"]),
            }
    return public


def _utc_minute(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%d %H:%M UTC")


def _prepare_tool_message(message: BaseMessage, *, latest_run: bool = True) -> BaseMessage:
    """Keep bulky device logs and storage URIs out of the model's context.

    Preserve artifact IDs for follow-up calls such as panel data attachments.
    The original tool result remains available to the agent API.
    """
    if not isinstance(message, ToolMessage):
        return message
    content = message.content
    if not isinstance(content, str):
        return message
    try:
        parsed = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return message
    if not isinstance(parsed, dict):
        return message
    stripped = {k: v for k, v in parsed.items() if k != "wot_calls"}
    if message.name == "run_code":
        # Only the newest run describes what is saved now. Runs from before
        # version 0.4 list variables of a session that no longer exists.
        for key in ("saved_data", "saved_data_until", "available_data", "available_data_until"):
            stripped.pop(key, None)
        if latest_run and (saved := _saved_data(parsed)):
            stripped["saved_data"] = saved
    if message.name == "run_code" and isinstance(parsed.get("artifacts"), list):
        stripped["artifacts"] = [
            {k: v for k, v in artifact.items() if k not in {"uri", "content_uri"}}
            if isinstance(artifact, dict) and artifact.get("kind") == "file"
            else artifact
            for artifact in parsed["artifacts"]
        ]
    if stripped == parsed:
        return message
    return message.model_copy(update={"content": json.dumps(stripped)})


def _count_tokens(messages: Sequence[BaseMessage]) -> int:
    """Token counter used for prompt-budget trimming.

    ``count_tokens_approximately``'s char-based heuristic assumes generic
    English-text token/char ratios, which don't match whatever model is
    actually serving the request (e.g. Qwen via vLLM, not OpenAI).
    ``use_usage_metadata_scaling`` calibrates the estimate against the real
    ``usage_metadata.total_tokens`` the model itself already reported on its
    most recent response in this conversation, so counts track the actual
    tokenizer in use. It degrades gracefully to the plain heuristic when no
    usage metadata is available yet (e.g. the first turn, or in tests).
    """
    return count_tokens_approximately(list(messages), use_usage_metadata_scaling=True)


def _group_conversation_units(messages: Sequence[BaseMessage]) -> list[list[BaseMessage]]:
    """Split an already-sanitized conversation into atomic eviction units.

    A unit is either one ordinary message, or an AIMessage with tool_calls
    together with every one of its matching ToolMessages. Trimming (below)
    only ever drops or keeps a whole unit, so it can no longer cut through the
    middle of a tool call/result pair -- there's nothing left to repair after.
    This relies on ``_sanitize_message_sequence`` having already run so every
    AIMessage.tool_calls entry here is guaranteed to have a matching
    ToolMessage immediately following it.
    """
    units: list[list[BaseMessage]] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        if isinstance(message, AIMessage) and message.tool_calls:
            tool_call_ids = {tool_call["id"] for tool_call in message.tool_calls}
            group: list[BaseMessage] = [message]
            next_index = index + 1
            while next_index < len(messages):
                candidate = messages[next_index]
                if not isinstance(candidate, ToolMessage) or candidate.tool_call_id not in (
                    tool_call_ids
                ):
                    break
                group.append(candidate)
                next_index += 1
            units.append(group)
            index = next_index
            continue
        units.append([message])
        index += 1
    return units


def _fit_units_to_budget(units: list[list[BaseMessage]], max_tokens: int) -> list[BaseMessage]:
    """Keep whole units, most-recent first, until the token budget runs out.

    The most recent unit is always kept even if it alone exceeds the budget,
    so a tight budget never returns nothing. Some model chat templates
    (Qwen3.5's, notably, served via vLLM) also reject a request that's
    entirely tool-call/tool-response content with no user-authored message
    anywhere in it ("No user query found in messages."), so the unit holding
    the current turn's HumanMessage is always kept too, regardless of budget.
    """
    keep = [False] * len(units)
    budget = max_tokens
    any_kept = False
    for index in range(len(units) - 1, -1, -1):
        cost = _count_tokens(units[index])
        if not any_kept or cost <= budget:
            keep[index] = True
            any_kept = True
            budget -= cost
        else:
            break

    human_index = next(
        (
            index
            for index in range(len(units) - 1, -1, -1)
            if isinstance(units[index][0], HumanMessage)
        ),
        None,
    )
    if human_index is not None:
        keep[human_index] = True

    result = [message for index, unit in enumerate(units) if keep[index] for message in unit]
    if result and isinstance(result[0], SystemMessage):
        result.pop(0)
    return result


def _trim_conversation(messages: Sequence[BaseMessage], max_tokens: int) -> list[BaseMessage]:
    # Strip ``wot_calls`` BEFORE counting tokens: those device-interaction
    # payloads are removed from the prompt anyway, but a single run_code result
    # can carry megabytes of them. Trimming on the un-stripped messages let that
    # invisible data consume the whole budget and evict the real conversation.
    latest_run = next(
        (
            msg
            for msg in reversed(messages)
            # A run that was refused or got lost says nothing about saved data.
            if isinstance(msg, ToolMessage)
            and msg.name == "run_code"
            and isinstance(msg.content, str)
            and '"saved_data"' in msg.content
        ),
        None,
    )
    prepared = [_prepare_tool_message(msg, latest_run=msg is latest_run) for msg in messages]
    # Repair tool_call/ToolMessage pairing BEFORE grouping into eviction units
    # (below), so every unit is already internally valid going in -- trimming
    # can then only ever drop or keep a whole unit, never cut through one.
    sanitized = _sanitize_message_sequence(prepared)
    units = _group_conversation_units(sanitized)
    return _fit_units_to_budget(units, max_tokens)


def _sanitize_message_sequence(messages: Sequence[BaseMessage]) -> list[BaseMessage]:
    """Ensure every AI tool_call has a matching ToolMessage and vice-versa."""
    sanitized: list[BaseMessage] = []
    index = 0

    while index < len(messages):
        message = messages[index]

        # AI message with tool calls: collect all following ToolMessages that match.
        if isinstance(message, AIMessage) and message.tool_calls:
            tool_messages: list[ToolMessage] = []
            next_index = index + 1
            while next_index < len(messages):
                next_message = messages[next_index]
                if not isinstance(next_message, ToolMessage):
                    break
                tool_messages.append(next_message)
                next_index += 1

            if not tool_messages:
                # No tool results at all — drop the AI tool-call message.
                index += 1
                continue

            # Keep only tool_calls that have a matching ToolMessage.
            matched_ids = {tm.tool_call_id for tm in tool_messages}
            matched_calls = [tc for tc in message.tool_calls if tc["id"] in matched_ids]

            if not matched_calls:
                index = next_index
                continue

            # Patch the AI message to only reference matched calls.
            sanitized_message = message
            if len(matched_calls) != len(message.tool_calls):
                additional_kwargs = dict(message.additional_kwargs)
                if additional_kwargs.get("tool_calls"):
                    additional_kwargs["tool_calls"] = [
                        tool_call
                        for tool_call in additional_kwargs["tool_calls"]
                        if tool_call.get("id") in matched_ids
                    ]
                sanitized_message = message.model_copy(
                    update={
                        "tool_calls": matched_calls,
                        "additional_kwargs": additional_kwargs,
                    }
                )

            matched_tool_messages = [tm for tm in tool_messages if tm.tool_call_id in matched_ids]
            sanitized.append(sanitized_message)
            sanitized.extend(matched_tool_messages)
            index = next_index
            continue

        # Orphaned ToolMessage without preceding AI tool call — drop it.
        if isinstance(message, ToolMessage):
            index += 1
            continue

        sanitized.append(message)
        index += 1

    return sanitized


def _make_router_messages(messages: Sequence[BaseMessage], max_tokens: int) -> list[BaseMessage]:
    trimmed = trim_messages(
        messages,
        max_tokens=max_tokens,
        token_counter=_count_tokens,
        strategy="last",
        start_on="human",
        include_system=False,
        allow_partial=False,
    )
    sanitized = _sanitize_message_sequence(trimmed)
    conversational = [
        message
        for message in sanitized
        if not isinstance(message, ToolMessage)
        and not (isinstance(message, AIMessage) and message.tool_calls)
    ]
    tail = conversational[-3:]

    if not any(isinstance(message, HumanMessage) for message in tail):
        summary = "\n".join(
            f"{message.type}: {message.content}" for message in tail if message.content
        )
        tail = [HumanMessage(content=summary or "Classify the latest request.")]

    return tail


def _latest_run_code_source(messages: Sequence[BaseMessage]) -> str | None:
    """Return the source of the most recent run_code tool call, if any.

    The virtual_things branch has no run_code tool, and a large analysis result
    is usually trimmed out of its context window. Pinning the source lets the
    model reuse prior modelling logic instead of re-deriving it from scratch.
    """
    for message in reversed(messages):
        if not isinstance(message, AIMessage) or not message.tool_calls:
            continue
        for tool_call in message.tool_calls:
            if tool_call.get("name") != "run_code":
                continue
            args = tool_call.get("args") or {}
            source = args.get("code") if isinstance(args, dict) else None
            if isinstance(source, str) and source.strip():
                return source.strip()
    return None


def _prior_analysis_block(messages: Sequence[BaseMessage]) -> str:
    source = _latest_run_code_source(messages)
    if not source:
        return ""
    return f"\n\n## Prior Analysis Code\n```python\n{source}\n```"


def _make_node_prompt(system_text: str, max_tokens: int):
    system_message = SystemMessage(content=system_text)

    def prompt(state: WotbotState) -> list[BaseMessage]:
        trimmed = _trim_conversation(state["messages"], max_tokens)
        return [system_message, *trimmed]

    return prompt


def _active_tools_for_config(tools: list[Any], config: RunnableConfig | None) -> list[Any]:
    if not tools:
        return []

    return [
        tool
        for tool in tools
        # The model is only offered what the person it acts for may use.
        if tool_allowed(getattr(tool, "name", ""))
    ]


def _thread_id_from_config(config: RunnableConfig | None) -> str | None:
    configurable = config.get("configurable", {}) if config else {}
    thread_id = configurable.get("thread_id") or configurable.get("threadId")
    return thread_id if isinstance(thread_id, str) and thread_id else None


def _merge_leading_system_messages(messages: list[BaseMessage]) -> list[BaseMessage]:
    """Fold the system messages at the start of a prompt into one.

    Some chat templates (Qwen, many vLLM-served models) reject any system
    message that is not the very first message. The static node prompt stays
    first, so provider prompt-prefix caching is unaffected.
    """
    leading = 0
    while (
        leading < len(messages)
        and isinstance(messages[leading], SystemMessage)
        and isinstance(messages[leading].content, str)
    ):
        leading += 1
    if leading < 2:
        return messages
    merged = "\n\n".join(str(message.content) for message in messages[:leading])
    return [SystemMessage(content=merged), *messages[leading:]]


async def _with_caller_context(messages: list[BaseMessage]) -> list[BaseMessage]:
    # Keep tenant guidance and caller restrictions after the static prompt
    # so providers can cache the shared prefix across tenants and users.
    guidance = await asyncio.to_thread(tenant_guidance)
    notes = [
        SystemMessage(content=text) for text in (guidance, features_note(), rights_note()) if text
    ]
    if not notes or not messages:
        return messages
    return [messages[0], *notes, *messages[1:]]


async def _with_call_context(
    messages: list[BaseMessage],
    *,
    config: RunnableConfig | None,
) -> list[BaseMessage]:
    # Every user-facing branch builds its per-call context here, so this is
    # also where the active tenant's guidance and the caller's limits are added.
    messages = await _with_caller_context(messages)
    if config and config.get("configurable", {}).get("external_agent"):
        messages = [
            messages[0],
            SystemMessage(
                content=(
                    "This request comes from an external agent through the agent API. "
                    "Use the normal tools and router. Generated outputs are exported as artifacts; "
                    "panels are saved automatically and include a panel link. "
                    "Explain results independently of the client layout. Never invent URLs. "
                    "Credentials are provisioned through the credential API. Never request "
                    "them in conversation content."
                )
            ),
            *messages[1:],
        ]
    return _merge_leading_system_messages(messages)


def _tool_names(tools: list[Any]) -> list[str]:
    return sorted(str(name) for tool in tools if (name := getattr(tool, "name", None)))


def _bind_runnable(
    llm: ChatOpenAI,
    active_tools: list[Any],
    *,
    parallel_tool_calls: bool,
):
    if active_tools:
        # Tools accept open JSON objects (TD schemas, shared state, action input).
        # Provider defaults can normalize these into closed strict schemas, making
        # the model emit {} or null. Keep those objects open on the wire; tool
        # contracts still validate arguments and reject unknown outer fields.
        return llm.bind_tools(active_tools, strict=False, parallel_tool_calls=parallel_tool_calls)
    return llm


def _log_branch_entry(
    branch: str,
    *,
    config: RunnableConfig | None,
    active_tools: list[Any],
    parallel_tool_calls: bool,
) -> None:
    names = _tool_names(active_tools)
    logger.debug(
        "Agent branch entered branch=%s thread_id=%s tool_count=%d tools=%s parallel_tool_calls=%s",
        branch,
        _thread_id_from_config(config),
        len(names),
        names,
        parallel_tool_calls,
    )


def make_router_node(llm: ChatOpenAI, max_tokens: int):
    """Classify the current request into a single graph branch."""
    structured_llm = llm.with_structured_output(IntentClassification)
    system_message = SystemMessage(content=ROUTER_PROMPT)

    async def router(state: WotbotState, config: Optional[RunnableConfig] = None):
        await refresh_policy()
        tail = _make_router_messages(state["messages"], max_tokens)
        router_config = dict(config or {})
        tags = list(router_config.get("tags") or [])
        if NOSTREAM_TAG not in tags:
            tags.append(NOSTREAM_TAG)
        router_config["tags"] = tags
        result = cast(
            IntentClassification,
            await structured_llm.ainvoke(
                [system_message, *tail],
                config=cast(RunnableConfig, router_config),
            ),
        )
        logger.info(
            "Router classified intent thread_id=%s intent=%s",
            _thread_id_from_config(config),
            result.intent,
        )
        return {"intent": result.intent}

    return router


def _prepare_branch_runnable(
    llm: ChatOpenAI,
    tools: list[Any],
    *,
    config: RunnableConfig | None,
    parallel_tool_calls: bool,
    branch_name: str,
):
    """Bind the tools available to this caller for the current branch."""
    active_tools = _active_tools_for_config(tools, config)
    _log_branch_entry(
        branch_name,
        config=config,
        active_tools=active_tools,
        parallel_tool_calls=parallel_tool_calls,
    )
    return _bind_runnable(
        llm,
        active_tools,
        parallel_tool_calls=parallel_tool_calls,
    )


def _make_llm_node(
    llm: ChatOpenAI,
    *,
    tools: list[Any],
    system_text: str,
    max_tokens: int,
    parallel_tool_calls: bool = True,
    branch_name: str = "llm",
):
    prompt = _make_node_prompt(system_text, max_tokens)

    # NOTE: keep ``config`` typed as ``Optional[RunnableConfig]``. With
    # ``from __future__ import annotations`` the annotation is a string, and
    # LangGraph only injects the runtime config when it reads as
    # ``"RunnableConfig"`` or ``"Optional[RunnableConfig]"``. Writing it as
    # ``RunnableConfig | None`` silently disables injection, so ``config`` (and
    # with it the caller's thread and agent-API context) arrives as ``None``.
    async def node(state: WotbotState, config: Optional[RunnableConfig] = None):
        await refresh_policy()
        runnable = _prepare_branch_runnable(
            llm,
            tools,
            config=config,
            parallel_tool_calls=parallel_tool_calls,
            branch_name=branch_name,
        )
        messages = await _with_call_context(
            prompt(state),
            config=config,
        )
        response = await runnable.ainvoke(messages)
        return {"messages": [response]}

    return node


def make_things_node(
    llm: ChatOpenAI,
    tools: list[Any],
    max_tokens: int,
    *,
    parallel_tool_calls: bool = True,
    handoff_note: str = "",
    response_instructions: str = "",
):
    # The current time is deliberately not inlined into the system text; it
    # comes from the get_current_time tool so the prompt prefix stays
    # byte-identical and eligible for provider prefix caching.
    prompt = THINGS_PROMPT if "discover_external" in _tool_names(tools) else LOCAL_THINGS_PROMPT
    return _make_llm_node(
        llm,
        tools=tools,
        system_text=prompt + handoff_note + response_instructions,
        max_tokens=max_tokens,
        parallel_tool_calls=parallel_tool_calls,
        branch_name="things",
    )


def make_analysis_node(
    llm: ChatOpenAI,
    tools: list[Any],
    max_tokens: int,
    *,
    parallel_tool_calls: bool = True,
    handoff_note: str = "",
    response_instructions: str = "",
):
    return _make_llm_node(
        llm,
        tools=tools,
        system_text=ANALYSIS_PROMPT + handoff_note + response_instructions,
        max_tokens=max_tokens,
        parallel_tool_calls=parallel_tool_calls,
        branch_name="analysis",
    )


def make_virtual_things_node(
    llm: ChatOpenAI,
    tools: list[Any],
    max_tokens: int,
    *,
    parallel_tool_calls: bool = True,
    handoff_note: str = "",
    response_instructions: str = "",
):
    # Static except for the prior-analysis block, which is derived from state and
    # only changes when new run_code output lands. See make_analysis_node for why
    # the current time is a tool rather than an inlined block.
    system_prefix = VIRTUAL_THINGS_PROMPT + handoff_note + response_instructions

    # ``config`` typing must stay ``Optional[RunnableConfig]``; see _make_llm_node.
    async def node(state: WotbotState, config: Optional[RunnableConfig] = None):
        await refresh_policy()
        system_message = SystemMessage(
            content=system_prefix + _prior_analysis_block(state["messages"])
        )
        trimmed = _trim_conversation(state["messages"], max_tokens)
        messages = await _with_call_context(
            [system_message, *trimmed],
            config=config,
        )
        runnable = _prepare_branch_runnable(
            llm,
            tools,
            config=config,
            parallel_tool_calls=parallel_tool_calls,
            branch_name="virtual_things",
        )
        response = await runnable.ainvoke(messages)
        return {"messages": [response]}

    return node


def make_dispatch_node(targets: dict[str, str]):
    """Route a finished action branch into its requested successor branch.

    Reads ``state["next"]`` (set by the route_to handoff tool), clears it, and
    jumps to the mapped target node or ends the turn if no target matches.
    """

    def dispatch(state: WotbotState) -> Command:
        requested = state.get("next")
        goto = targets.get(requested, END) if requested else END
        if requested and goto == END:
            logger.warning(
                "Agent handoff target unknown requested=%s resolved=%s",
                requested,
                END,
            )
        elif requested:
            logger.info(
                "Agent handoff dispatch requested=%s resolved=%s",
                requested,
                goto,
            )
        else:
            logger.info("Agent handoff dispatch fallthrough resolved=%s", goto)
        return Command(goto=goto, update={"next": None})

    return dispatch
