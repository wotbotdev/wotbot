"""Agent tool registries.

This package re-exports local, runtime, and virtual Thing authoring tools used by the LangGraph nodes. `LOCAL_TOOLS` provides the ordered
default local toolset consumed by graph builders, while `REGISTRY_TOOLS` exposes
discovered WoT tools.
"""

from wotbot.agent.tools.create_web_interface import create_web_interface, get_web_interface
from wotbot.agent.tools.external_discovery import (
    discover_external,
    onboard_candidate,
    register_external_source,
    sources_search,
)
from wotbot.agent.tools.get_current_time import get_current_time
from wotbot.agent.tools.run_code import run_code
from wotbot.agent.tools.virtual_things import (
    activate_virtual_thing,
    add_virtual_action,
    add_virtual_event,
    add_virtual_property,
    create_virtual_thing,
    delete_virtual_thing,
    emit_virtual_thing_event,
)
from wotbot.agent.tools.wot_registry import REGISTRY_TOOLS as REGISTRY_TOOLS
from wotbot.discovery.registry import PROVIDERS

_DISCOVERY_TOOLS = [sources_search, discover_external, onboard_candidate, register_external_source]

ALL_LOCAL_TOOLS = [
    run_code,
    create_web_interface,
    get_web_interface,
    get_current_time,
    *_DISCOVERY_TOOLS,
    create_virtual_thing,
    add_virtual_property,
    add_virtual_action,
    add_virtual_event,
    activate_virtual_thing,
    delete_virtual_thing,
    emit_virtual_thing_event,
]

LOCAL_TOOLS = [tool for tool in ALL_LOCAL_TOOLS if PROVIDERS or tool not in _DISCOVERY_TOOLS]

__all__ = [
    "ALL_LOCAL_TOOLS",
    "LOCAL_TOOLS",
    "REGISTRY_TOOLS",
    "activate_virtual_thing",
    "add_virtual_action",
    "add_virtual_event",
    "add_virtual_property",
    "create_virtual_thing",
    "create_web_interface",
    "delete_virtual_thing",
    "discover_external",
    "emit_virtual_thing_event",
    "get_current_time",
    "get_web_interface",
    "onboard_candidate",
    "register_external_source",
    "run_code",
    "sources_search",
]
