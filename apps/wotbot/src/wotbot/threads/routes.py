"""FastAPI routes for chat thread metadata and history."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import StreamingResponse

from wotbot.auth.actor import actor_for_caller, bind_actor
from wotbot.auth.models import User
from wotbot.clients.code_executor import CodeExecutorClient
from wotbot.core.sse import sse_with_heartbeat
from wotbot.threads.access import ensure_thread_access
from wotbot.threads.messages import checkpoint_thread_state
from wotbot.threads.models import (
    DEFAULT_THREAD_TITLE,
    CreateThreadRequest,
    UpdateThreadTitleRequest,
)
from wotbot.threads.runs import RunRegistry, fork_before_message, stream_run
from wotbot.threads.store import (
    create_thread,
    get_thread,
    list_threads,
    update_thread_title,
)
from wotbot.threads.store import (
    delete_thread as delete_thread_metadata,
)

logger = logging.getLogger(__name__)


async def _get_thread_messages_payload(
    *,
    get_checkpointer: Callable[[], Any | None],
    thread_id: str,
) -> list[dict[str, Any]]:
    checkpointer = get_checkpointer()
    if checkpointer is None:
        raise HTTPException(status_code=503, detail="Checkpointer not ready")

    state = await checkpoint_thread_state(checkpointer, thread_id)
    messages = state["values"]["messages"]
    return messages if isinstance(messages, list) else []


async def _create_thread_record(
    body: CreateThreadRequest | None, *, owner_user_id: str | None
) -> dict[str, Any]:
    payload = body or CreateThreadRequest()
    return await asyncio.to_thread(
        create_thread,
        thread_id=payload.id,
        title=payload.title or DEFAULT_THREAD_TITLE,
        created_at=payload.created_at,
        updated_at=payload.updated_at,
        owner_user_id=owner_user_id,
    )


async def _update_thread_record(
    *,
    thread_id: str,
    body: UpdateThreadTitleRequest,
) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(
            update_thread_title,
            thread_id=thread_id,
            title=body.title,
            force=body.force,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _thread_record_with_messages(
    *,
    get_checkpointer: Callable[[], Any | None],
    thread_id: str,
) -> dict[str, Any]:
    record = await asyncio.to_thread(get_thread, thread_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Thread not found")

    messages = await _get_thread_messages_payload(
        get_checkpointer=get_checkpointer,
        thread_id=thread_id,
    )
    return {**record, "messages": messages}


async def _delete_thread_record(
    *,
    get_checkpointer: Callable[[], Any | None],
    thread_id: str,
) -> dict[str, Any]:
    checkpointer = get_checkpointer()
    if checkpointer is not None:
        await checkpointer.adelete_thread(thread_id)

    deleted = await asyncio.to_thread(delete_thread_metadata, thread_id)

    return {
        "ok": True,
        "thread_id": thread_id,
        "deleted": deleted,
    }


def create_threads_router(
    *,
    get_checkpointer: Callable[[], Any | None],
    authorize: Callable[[Request], Awaitable[User | None]],
    get_graph: Callable[[], Any | None],
    get_settings: Callable[[], Any | None],
    run_registry: RunRegistry | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/threads", tags=["threads"])
    # Shared with the A2A router so an external agent and the chat UI cannot
    # start concurrent runs on the same thread.
    run_registry = run_registry or RunRegistry()

    def _heartbeat_timeout() -> float | None:
        settings = get_settings()
        interval = settings.sse_heartbeat_seconds if settings else 15.0
        return interval if interval and interval > 0 else None

    @router.get("")
    async def get_threads(request: Request):
        caller = await authorize(request)
        owner = caller.account_id if caller is not None else None
        return await asyncio.to_thread(partial(list_threads, owner_user_id=owner))

    @router.post("")
    async def post_thread(
        request: Request,
        body: CreateThreadRequest | None = Body(default=None),
    ):
        caller = await authorize(request)
        if body and body.id:
            await ensure_thread_access(caller, body.id, allow_missing=True)

        owner = caller.account_id if caller is not None else None
        return await _create_thread_record(body, owner_user_id=owner)

    @router.patch("/{thread_id}")
    async def patch_thread(
        thread_id: str,
        request: Request,
        body: UpdateThreadTitleRequest,
    ):
        caller = await authorize(request)
        await ensure_thread_access(caller, thread_id)

        return await _update_thread_record(thread_id=thread_id, body=body)

    @router.get("/{thread_id}")
    async def get_thread_by_id(thread_id: str, request: Request):
        caller = await authorize(request)
        await ensure_thread_access(caller, thread_id)

        return await _thread_record_with_messages(
            get_checkpointer=get_checkpointer,
            thread_id=thread_id,
        )

    @router.get("/{thread_id}/state")
    async def get_thread_state(thread_id: str, request: Request):
        """Seed ``useStream``'s ``initialValues``.

        A custom transport has no ``fetchStateHistory``, so the client cannot
        load history itself; it reads it from here.
        """
        caller = await authorize(request)
        await ensure_thread_access(caller, thread_id)

        checkpointer = get_checkpointer()
        if checkpointer is None:
            raise HTTPException(status_code=503, detail="Checkpointer not ready")

        return await checkpoint_thread_state(checkpointer, thread_id)

    @router.post("/{thread_id}/runs/stream")
    async def post_thread_run_stream(
        thread_id: str,
        request: Request,
        body: dict[str, Any] | None = Body(default=None),
    ):
        """Stream one graph run as SSE for ``FetchStreamTransport``.

        The client posts ``{input, context, command}``; see ``threads/runs.py``
        for the frame format it expects back.
        """
        caller = await authorize(request)
        await ensure_thread_access(caller, thread_id)
        # The agent acts with the caller's rights; the run's task inherits this.
        bind_actor(actor_for_caller(caller))

        graph = get_graph()
        if graph is None:
            raise HTTPException(status_code=503, detail="Graph not ready")

        payload = body or {}
        frames = stream_run(
            graph=graph,
            registry=run_registry,
            thread_id=thread_id,
            input_data=payload.get("input"),
            context=payload.get("context"),
            command=payload.get("command"),
        )
        return StreamingResponse(
            sse_with_heartbeat(frames, _heartbeat_timeout()),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/{thread_id}/runs/fork")
    async def post_thread_run_fork(
        thread_id: str,
        request: Request,
        body: dict[str, Any] | None = Body(default=None),
    ):
        """Rewind this thread to just before ``message_id``, for message edits.

        The client forks first, then submits the edited text as a normal run,
        so the superseded turn is replaced rather than duplicated.
        """
        caller = await authorize(request)
        await ensure_thread_access(caller, thread_id)

        graph = get_graph()
        if graph is None:
            raise HTTPException(status_code=503, detail="Graph not ready")

        message_id = (body or {}).get("message_id")
        if not isinstance(message_id, str) or not message_id:
            raise HTTPException(status_code=400, detail="message_id is required")

        if run_registry.is_running(thread_id):
            raise HTTPException(
                status_code=409,
                detail="Cannot edit a thread while its response is still running",
            )

        async with run_registry.thread_lock(thread_id):
            if run_registry.is_running(thread_id):
                raise HTTPException(
                    status_code=409,
                    detail="Cannot edit a thread while its response is still running",
                )
            forked = await fork_before_message(
                graph=graph,
                thread_id=thread_id,
                message_id=message_id,
            )
        return {"thread_id": thread_id, "forked": forked}

    @router.post("/{thread_id}/runs/cancel")
    async def post_thread_run_cancel(thread_id: str, request: Request):
        """Stop the in-flight run for this thread."""
        caller = await authorize(request)
        await ensure_thread_access(caller, thread_id)

        return {"thread_id": thread_id, "cancelled": run_registry.cancel(thread_id)}

    @router.delete("/{thread_id}")
    async def delete_thread(thread_id: str, request: Request):
        caller = await authorize(request)
        await ensure_thread_access(caller, thread_id)

        # A finishing run synchronizes thread metadata after writing its final
        # checkpoint. Wait for that cleanup before deleting, otherwise the chat
        # can reappear immediately after a successful DELETE response.
        await run_registry.cancel_and_wait(thread_id)
        async with run_registry.thread_lock(thread_id):
            result = await _delete_thread_record(
                get_checkpointer=get_checkpointer,
                thread_id=thread_id,
            )
        # The chat's code session (its variables, its worker) goes with it.
        settings = get_settings()
        if settings is not None:
            try:
                await CodeExecutorClient(settings).delete_session(thread_id)
            except Exception as exc:
                logger.warning("Could not end the code session of thread %s: %s", thread_id, exc)
                result["code_session_deleted"] = False
        return result

    return router
