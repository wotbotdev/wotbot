"""Tool grouping helpers for the WoTBot agent graph.

The graph is handed two flat lists of LangChain tools (see ``agent.tools``):

* **registry tools** cover Thing catalog/search operations and the external
  ``wot_runtime`` service (live device reads, writes, action invocations,
  subscriptions).
* **local tools** are the agent's own first-party tools: ``get_current_time``
  (in-process), ``run_code`` (code-executor), ``create_web_interface``, the
  external discovery tools and the virtual Thing authoring tools.

Each graph node only gets a subset of these (e.g. the chat ``respond`` node has
no device-write tools). This module is the single place that maps tool *names*
to those functional groups, so the routing policy lives in one spot instead of
being scattered across ``builder``.
"""

import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

# Registry tools, grouped by what they do.
_DISCOVERY_NAMES = {
    "registry_health",
    "things_list",
    "things_search",
    "things_sparql",
    "describe_rdf_schema",
}
_INSPECT_NAMES = {
    "things_validate",
    "things_get",
    "wot_get_action",
    "wot_get_property",
    "wot_get_event",
}
_RUNTIME_READ_NAMES = {
    "wot_get_runtime_health",
    "wot_read_property",
    "wot_observe_property",
}
_RUNTIME_WRITE_NAMES = {
    "things_upsert",
    "things_delete",
    "wot_invoke_action",
    "wot_write_property",
    "wot_subscribe_event",
    "wot_remove_subscription",
}
_RUNTIME_NAMES = _RUNTIME_READ_NAMES | _RUNTIME_WRITE_NAMES
_VIRTUAL_AUTHORING_RUNTIME_NAMES = {
    "wot_get_runtime_health",
    "wot_read_property",
    "wot_invoke_action",
    "wot_subscribe_event",
    "wot_remove_subscription",
}
# Tools the discovery branch needs on top of the runtime group it already receives.
# ``things_upsert`` and ``things_delete`` are deliberately absent: they live in
# _RUNTIME_WRITE_NAMES, and listing them here too would send each to the model twice.
_DISCOVERY_AUTHORING_NAMES = {
    "things_validate",
    "things_get",
}

# Local tools that are referenced individually by the graph.
_GET_CURRENT_TIME = "get_current_time"
_RUN_CODE = "run_code"
_CREATE_WEB_INTERFACE = "create_web_interface"
_EXTERNAL_DISCOVERY_NAMES = {
    "sources_search",
    "discover_external",
    "onboard_candidate",
    "register_external_source",
}
_VIRTUAL_THING_NAMES = {
    "create_virtual_thing",
    "add_virtual_property",
    "add_virtual_action",
    "add_virtual_event",
    "activate_virtual_thing",
    "delete_virtual_thing",
    "emit_virtual_thing_event",
}


@dataclass(frozen=True)
class RegistryToolGroups:
    discovery: list[Any]
    inspect: list[Any]
    runtime: list[Any]
    runtime_read: list[Any]
    virtual_authoring_runtime: list[Any]
    discovery_authoring: list[Any]

    @property
    def discovery_and_inspect(self) -> list[Any]:
        return [*self.discovery, *self.inspect]


@dataclass(frozen=True)
class LocalToolGroups:
    get_current_time: Any
    run_code: Any
    create_web_interface: Any | None
    external_discovery_tools: list[Any]
    virtual_thing_tools: list[Any]


def partition_registry_tools(registry_tools: list[Any]) -> RegistryToolGroups:
    """Split registry tools into functional groups by explicit name."""
    discovery: list[Any] = []
    inspect: list[Any] = []
    runtime: list[Any] = []
    runtime_read: list[Any] = []
    virtual_authoring_runtime: list[Any] = []
    discovery_authoring: list[Any] = []

    for tool in registry_tools:
        name = tool.name
        if name in _DISCOVERY_NAMES:
            discovery.append(tool)
        if name in _INSPECT_NAMES:
            inspect.append(tool)
        if name in _RUNTIME_NAMES:
            runtime.append(tool)
            if name in _RUNTIME_READ_NAMES:
                runtime_read.append(tool)
            if name in _VIRTUAL_AUTHORING_RUNTIME_NAMES:
                virtual_authoring_runtime.append(tool)
        if name in _DISCOVERY_AUTHORING_NAMES:
            discovery_authoring.append(tool)
            # If already in runtime, also pull into discovery_authoring
        if (
            name not in _DISCOVERY_NAMES
            and name not in _INSPECT_NAMES
            and name not in _RUNTIME_NAMES
            and name not in _DISCOVERY_AUTHORING_NAMES
        ):
            logger.debug("Registry tool %r not assigned to any partition group", name)

    return RegistryToolGroups(
        discovery=discovery,
        inspect=inspect,
        runtime=runtime,
        runtime_read=runtime_read,
        virtual_authoring_runtime=virtual_authoring_runtime,
        discovery_authoring=discovery_authoring,
    )


def group_local_tools(local_tools: list[Any]) -> LocalToolGroups:
    """Return the local tools required by the graph by their explicit names."""
    tools_by_name = {tool.name: tool for tool in local_tools}
    missing = [name for name in (_GET_CURRENT_TIME, _RUN_CODE) if name not in tools_by_name]
    if missing:
        raise ValueError(f"Missing required local tools: {', '.join(sorted(missing))}")

    return LocalToolGroups(
        get_current_time=tools_by_name[_GET_CURRENT_TIME],
        run_code=tools_by_name[_RUN_CODE],
        create_web_interface=tools_by_name.get(_CREATE_WEB_INTERFACE),
        external_discovery_tools=[
            tool for tool in local_tools if tool.name in _EXTERNAL_DISCOVERY_NAMES
        ],
        virtual_thing_tools=[tool for tool in local_tools if tool.name in _VIRTUAL_THING_NAMES],
    )
