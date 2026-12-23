"""External cleanup that must finish before releasing a thread ID."""

import httpx
from fastapi import HTTPException

from wotbot.clients.code_executor import CodeExecutorClient
from wotbot.core.settings import Settings


async def close_code_sessions(settings: Settings, thread_ids: list[str]) -> None:
    if not settings.code_execution_enabled:
        # This deployment has no executor, so there are no sessions.
        return
    executor = CodeExecutorClient(settings)
    try:
        for thread_id in thread_ids:
            await executor.delete_session(thread_id)
    except httpx.HTTPError as exc:
        # Keep the thread rows for retry. Closing a missing session succeeds.
        raise HTTPException(503, "Could not close code sessions. Retry deletion.") from exc
