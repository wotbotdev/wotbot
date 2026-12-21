"""WoTBot agent domain.

The agent package hosts the LangGraph orchestration layer behind the chat UI,
A2A and MCP. Incoming messages are routed into one of the chat, control,
analysis, discovery or virtual Thing authoring flows, then passed through
stateful LLM + tool loops with checkpoint-backed persistence.

``build_graph`` builds that graph. It is implemented in
:mod:`wotbot.agent.builder`; nodes and prompts live in :mod:`wotbot.agent.nodes`
and :mod:`wotbot.agent.prompts`.
"""

from wotbot.agent.builder import build_graph

__all__ = ["build_graph"]
