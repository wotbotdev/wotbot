"""Turning one URL a person pasted into a registered discovery source.

The registry decides which providers probe and in what order: every provider
declaring the ``detect`` capability is tried, most specific first. Nothing here
knows the name of any provider.
"""

from __future__ import annotations

import aiohttp

from wotbot.discovery.detection import DetectionContext
from wotbot.discovery.errors import ProviderError, SourceProtocolError
from wotbot.discovery.http import BoundedHttpClient
from wotbot.discovery.models import SourceDefinition
from wotbot.discovery.providers.base import DiscoveryProvider
from wotbot.discovery.registry import PROVIDERS


def detectors(registry: dict[str, DiscoveryProvider]) -> list[DiscoveryProvider]:
    """Return the detecting providers, most specific probe first."""

    return sorted(
        (provider for provider in registry.values() if "detect" in provider.capabilities),
        key=lambda provider: (provider.detect_priority, provider.name),
    )


async def resolve_public_source(
    url: str,
) -> tuple[SourceDefinition | None, list[str], bool]:
    """Probe a public URL against every detecting provider."""

    context = DetectionContext(
        url=url,
        # One budget for the whole detection, shared by every probe, so a long
        # provider list cannot multiply requests against a stranger's server.
        http=BoundedHttpClient(mode="public", max_requests=12, max_bytes=4 * 1024 * 1024),
    )
    for provider in detectors(PROVIDERS):
        try:
            source = await provider.inspect_public(context)
        except (aiohttp.ClientError, OSError, TimeoutError, ProviderError) as exc:
            context.note(f"{provider.name} probe failed: {exc}")
            continue
        if source is not None:
            if source.provider != provider.name or source.network_access != "public":
                raise SourceProtocolError("Public detector returned an inconsistent source")
            return source, context.evidence, True
    return None, context.evidence, False


async def resolve_private_source(
    url: str,
) -> tuple[SourceDefinition | None, list[str], bool]:
    """Only dedicated private probes may contact explicitly private sources."""
    evidence: list[str] = []
    for provider in PROVIDERS.values():
        if "detect_private" not in provider.capabilities:
            continue
        try:
            source = await provider.inspect_private(url, note=evidence.append)
        except (aiohttp.ClientError, OSError, TimeoutError, ProviderError) as exc:
            evidence.append(f"{provider.name} probe failed: {exc}")
            continue
        if source is not None:
            if source.provider != provider.name or source.network_access != "private":
                raise SourceProtocolError("Private detector returned an inconsistent source")
            return source, evidence, True
    return None, evidence, False
