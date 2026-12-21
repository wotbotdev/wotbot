"""Who may use a chat thread through the UI-facing thread routes."""

from __future__ import annotations

import asyncio

from fastapi import HTTPException

from wotbot.auth.models import User
from wotbot.tenants.context import current_tenant_id
from wotbot.threads.models import ThreadKind
from wotbot.threads.store import get_thread_access

_AGENT_API_KINDS = {ThreadKind.A2A.value, ThreadKind.MCP_RAW.value}


async def ensure_thread_access(
    caller: User | None, thread_id: str, *, allow_missing: bool = False
) -> None:
    """Answer 404 unless ``caller`` may use this thread.

    A2A and MCP conversations are only reachable through their own API: their
    IDs are handed to the calling agent, and could otherwise be replayed here
    to read, continue or delete another key's conversation. A signed-in user
    (``caller``) may only use their own threads in the active tenant; the UI
    server itself (``None``) may use chats in the selected tenant.
    """
    # Checkpoints and code sessions of the retired jobs have no Thread row and
    # may outlive them; never serve them as chats.
    if thread_id.startswith(("job:", "job-analysis:")):
        raise HTTPException(status_code=404, detail="Thread not found")
    access = await asyncio.to_thread(get_thread_access, thread_id)
    if access is not None and access.kind in _AGENT_API_KINDS:
        raise HTTPException(status_code=404, detail="Thread not found")
    if access is None:
        if allow_missing:
            return
        raise HTTPException(status_code=404, detail="Thread not found")
    if access.tenant_id != current_tenant_id() or (
        caller is not None and access.owner_user_id != caller.account_id
    ):
        raise HTTPException(status_code=404, detail="Thread not found")
