"""Which rights each agent tool needs.

The agent acts for someone (see ``wotbot.auth.actor``) and may only use the
tools that person's scopes allow. This table is the single place that says
which: tools whose scopes the actor lacks are not offered to the model, and
calling one anyway is refused (``ContractTool`` checks every call). A tool
missing from the table is refused to everyone, so a new tool must be added
here; a unit test checks that every tool is.

The scopes mirror the HTTP API's, so a member can do the same through the
agent as through the UI: read and search Things, but not change them, manage
sources or build virtual Things.
"""

from __future__ import annotations

from wotbot.auth.actor import Actor, current_actor
from wotbot.core.scopes import GROUP_ADMIN_SCOPE
from wotbot.tenants.policy import current_policy

TOOL_SCOPES: dict[str, tuple[str, ...]] = {
    # Always available: they reach no data the person could not see anyway.
    "get_current_time": (),
    "registry_health": (),
    "wot_get_runtime_health": (),
    "route_to": (),
    # Code runs in a sandbox; the device calls it makes are checked one by one.
    "run_code": (),
    "create_web_interface": (),
    "get_web_interface": ("things:read",),
    "panel_search": ("agent:invoke", "things:read"),
    "panel_get": ("agent:invoke", "things:read"),
    # Reading the catalog and live data.
    "things_list": ("things:read",),
    "things_get": ("things:read",),
    "wot_get_property": ("things:read",),
    "wot_get_action": ("things:read",),
    "wot_get_event": ("things:read",),
    "wot_read_property": ("things:read",),
    "wot_observe_property": ("things:read",),
    "wot_subscribe_event": ("things:read",),
    "wot_remove_subscription": ("things:read",),
    "things_search": ("search:read",),
    "things_sparql": ("search:read",),
    "describe_rdf_schema": ("search:read",),
    # Operating devices.
    # Also need the Thing shared for use; the runtime client checks that.
    "wot_write_property": ("things:operate",),
    "wot_invoke_action": ("things:operate",),
    # Changing the catalog.
    "things_validate": ("things:write",),
    "things_upsert": ("things:write",),
    "things_delete": ("things:delete",),
    "create_virtual_thing": ("things:write",),
    "add_virtual_property": ("things:write",),
    "add_virtual_action": ("things:write",),
    "add_virtual_event": ("things:write",),
    "activate_virtual_thing": ("things:write",),
    "emit_virtual_thing_event": ("things:write",),
    "delete_virtual_thing": ("things:delete",),
    # External sources.
    "sources_search": ("sources:manage",),
    "discover_external": ("sources:manage",),
    "register_external_source": ("sources:manage",),
    "onboard_candidate": ("sources:manage", "things:write"),
}

# Group admins may use these as well. The catalog lets them change only the Things of
# their own groups (``catalog.sharing.require_thing_right``).
GROUP_ADMIN_TOOLS = frozenset({"things_validate", "things_upsert", "things_delete"})

# What the person cannot do without a scope, for telling the model why tools
# are missing. Only scopes some tool needs are listed.
_SCOPE_ABILITIES: dict[str, str] = {
    "things:read": "read Things or their live data",
    "search:read": "search the Thing catalog",
    "things:operate": "write properties of Things or invoke their actions",
    "things:write": (
        "add, change or share Things, build virtual Things, or operate Things that "
        "are not shared with them for use"
    ),
    "things:delete": "delete Things",
    "sources:manage": "search external sources or add Things from them",
}


def tool_allowed(name: str, actor: Actor | None = None) -> bool:
    """Whether the actor (the current one by default) may use the named tool."""
    actor = actor if actor is not None else current_actor()
    required = TOOL_SCOPES.get(name)
    return (
        actor is not None
        and required is not None
        and (actor.can(*required) or (name in GROUP_ADMIN_TOOLS and actor.can(GROUP_ADMIN_SCOPE)))
        and current_policy().permits_tool(name)
    )


def refusal(name: str) -> str:
    """Why the current actor may not use the named tool (for the model)."""
    actor = current_actor()
    if actor is None:
        return "This request is not authorized to use tools; nothing was done."
    required = TOOL_SCOPES.get(name)
    if required is None:
        return f"The tool {name} is not available; nothing was done."
    if not current_policy().permits_tool(name):
        return "This feature is turned off here; nothing was done."
    missing = ", ".join(scope for scope in required if scope not in actor.scopes)
    return (
        f"The person you act for lacks the rights for {name} ({missing}); nothing was done. "
        "An administrator can do this for them."
    )


# What the model should not promise or try while a feature is off.
_FEATURE_ABILITIES: dict[str, str] = {
    "external_discovery": "search or add Things from external sources",
    "thing_operations": "write properties or invoke actions",
    "code_execution": "run Python code or draw charts (run_code)",
    "virtual_things": "build or change virtual Things",
    "panels": "build or edit panels, dashboards and other web interfaces",
    "rdf": "query the local Thing graph (things_sparql, describe_rdf_schema)",
}


def features_note() -> str | None:
    """A note for the model listing features that are off, if any."""
    off = current_policy().unavailable
    if not off:
        return None
    return (
        "Turned off here, for everyone: "
        + "; ".join(text for name, text in _FEATURE_ABILITIES.items() if name in off)
        + ". Tools for that are not available to you, even where these instructions mention "
        "them. If asked for it, say that it is turned off; otherwise use what is available."
    )


def rights_note() -> str | None:
    """A note for the model listing what the current actor may not do, if anything."""
    actor = current_actor()
    if actor is None:
        return None
    missing = [ability for scope, ability in _SCOPE_ABILITIES.items() if scope not in actor.scopes]
    if not missing:
        return None
    note = (
        "The person you act for may not "
        + "; ".join(missing)
        + ". Tools for that are not available to you. If asked to do it, say so and that "
        "an administrator can do it for them; do not attempt it another way, for example "
        "with run_code."
    )
    from wotbot.catalog.sharing import manages_things

    if actor.can(GROUP_ADMIN_SCOPE) and not manages_things(actor):
        note += (
            " They are an admin of one or more groups, though: they may add Things to these "
            "groups, and change or delete the Things that belong to them, through your tools "
            "for that. Sharing Things and storing credentials is done in the UI."
        )
    if not manages_things(actor):
        note += (
            " You see only the Things shared with them. They may write properties and "
            "invoke actions only of Things shared with them for use; for the others, "
            "such calls are refused."
        )
    return note
