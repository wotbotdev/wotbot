"""Use-case guidance for the agent, configured per tenant.

The guidance is read from the tenant registry and cached briefly, because
it is needed for every model call while changes are rare. The API process
drops its cache entry on every change; other processes (job worker, voice
agent) see the change after at most ``CACHE_TTL_SECONDS``.
"""

from __future__ import annotations

import time

from wotbot.tenants.binding import tenants_enabled
from wotbot.tenants.context import current_tenant_id

CACHE_TTL_SECONDS = 30.0

# tenant ID -> (expires at, title, guidance)
_cache: dict[str, tuple[float, str, str]] = {}


def _load(tenant_id: str) -> tuple[str, str]:
    from wotbot.core.database import get_session_factory
    from wotbot.tenants.models import Tenant

    with get_session_factory()() as session:
        row = session.get(Tenant, tenant_id)
        if row is None:
            return "", ""
        return row.title, row.prompt_extra


def tenant_guidance() -> str:
    """The active tenant's agent guidance as a prompt section, or ""."""
    if not tenants_enabled():
        return ""
    tenant_id = current_tenant_id()
    now = time.monotonic()
    cached = _cache.get(tenant_id)
    if cached is not None and cached[0] > now:
        _, title, guidance = cached
    else:
        title, guidance = _load(tenant_id)
        _cache[tenant_id] = (now + CACHE_TTL_SECONDS, title, guidance)

    guidance = guidance.strip()
    if not guidance:
        return ""
    heading = f"## Use-case guidance: {title}" if title else "## Use-case guidance"
    return f"{heading}\n{guidance}"


def invalidate_tenant_guidance(tenant_id: str | None = None) -> None:
    """Forget cached guidance for one tenant, or for all of them."""
    if tenant_id is None:
        _cache.clear()
    else:
        _cache.pop(tenant_id, None)
