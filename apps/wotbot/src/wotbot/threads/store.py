"""Bookkeeping for the threads behind A2A and MCP conversations."""

from __future__ import annotations

from wotbot.core.database import get_session_factory
from wotbot.core.time import utc_now
from wotbot.threads.models import Thread


def sync_thread_after_run(thread_id: str) -> None:
    """Record that a run of this conversation ended."""
    with get_session_factory()() as session:
        thread = session.get(Thread, thread_id)
        if thread is None:
            return
        thread.updated_at = utc_now().isoformat(timespec="milliseconds").replace("+00:00", "Z")
        session.commit()
