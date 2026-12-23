"""Provider interface. Importing it must not load other plugins."""

from wotbot.discovery.providers.base import DiscoveryProvider

__all__ = ["DiscoveryProvider"]
