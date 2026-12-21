"""Prompt templates for agent orchestration.

This package groups role-specific system prompts for routing, finding,
operating and adding Things, analysis tasks, and standalone virtual Thing
authoring.

The constants are consumed by graph construction in :mod:`wotbot.agent.builder`.
"""

from wotbot.agent.prompts.analysis import ANALYSIS_PROMPT
from wotbot.agent.prompts.handoff import HANDOFF_PROMPT
from wotbot.agent.prompts.router import ROUTER_PROMPT
from wotbot.agent.prompts.things import THINGS_PROMPT
from wotbot.agent.prompts.virtual_things import VIRTUAL_THINGS_PROMPT

__all__ = [
    "ANALYSIS_PROMPT",
    "HANDOFF_PROMPT",
    "ROUTER_PROMPT",
    "THINGS_PROMPT",
    "VIRTUAL_THINGS_PROMPT",
]
