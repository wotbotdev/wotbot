"""Load trusted deployment plugins once per process, before serving requests."""

from __future__ import annotations

import os
import re
from importlib.metadata import EntryPoint, entry_points

from wotbot.discovery.providers import DiscoveryProvider

ENTRY_POINT_GROUP = "wotbot.discovery.v1"


def _provider(entry: EntryPoint) -> DiscoveryProvider:
    implementation = entry.load()
    instance = implementation() if isinstance(implementation, type) else implementation
    if not isinstance(instance, DiscoveryProvider):
        raise TypeError(f"Invalid discovery provider {entry.value!r}")
    name = getattr(instance, "name", "")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]*", name) or name == "none":
        raise ValueError(f"Invalid discovery provider name: {name!r}")
    if entry.name and entry.name != name:
        raise ValueError(f"Discovery entry point {entry.name!r} exports provider {name!r}")
    return instance


def load_providers() -> dict[str, DiscoveryProvider]:
    """Only import explicitly enabled entry points or operator-specified legacy modules."""
    selection = os.getenv("WOTBOT_DISCOVERY_PROVIDERS", "").strip()
    if selection == "none":
        return {}
    modules = os.getenv("WOTBOT_DISCOVERY_PROVIDER_MODULES", "").strip()
    providers: dict[str, DiscoveryProvider] = {}
    if modules:
        if selection:
            raise ValueError(
                "Use either WOTBOT_DISCOVERY_PROVIDERS or WOTBOT_DISCOVERY_PROVIDER_MODULES"
            )
        for ref in modules.split(","):
            ref = ref.strip()
            if not ref:
                continue
            if not re.fullmatch(r"[\w.]+:[\w.]+", ref):
                raise ValueError(f"Invalid discovery provider module: {ref!r}")
            provider = _provider(EntryPoint(name="", value=ref, group=ENTRY_POINT_GROUP))
            if provider.name in providers:
                raise ValueError(f"Duplicate discovery provider: {provider.name}")
            providers[provider.name] = provider
    elif selection:
        installed = entry_points(group=ENTRY_POINT_GROUP)
        for part in selection.split(","):
            name = part.strip()
            matches = [entry for entry in installed if entry.name == name]
            if not name or name == "none":
                raise ValueError(f"Invalid WOTBOT_DISCOVERY_PROVIDERS: {selection!r}")
            if not matches:
                raise ValueError(
                    f"Discovery provider {name!r} is not installed for {ENTRY_POINT_GROUP}"
                )
            if len(matches) > 1 or name in providers:
                raise ValueError(f"Duplicate discovery provider: {name}")
            providers[name] = _provider(matches[0])
    return providers


PROVIDERS = load_providers()
