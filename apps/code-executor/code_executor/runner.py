"""Runs code: a new process for every run, a folder of saved data per chat."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import threading
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any
from uuid import uuid4

from code_executor.file_artifacts import FileArtifacts
from code_executor.loader import Loader
from code_executor.models import Settings
from code_executor.run_users import (
    RunUser,
    RunUsers,
    can_isolate,
    kill_processes,
    process_uid,
)
from code_executor.saved_data import SavedData, valid_name

logger = logging.getLogger(__name__)

_POLL_SECONDS = 0.2
_MAX_RESULT_BYTES = 64 * 1024 * 1024
_CHECK_DEVICES = (
    "Device actions it made before that remain. Check the device state before "
    "running any of it again."
)


class NotStartedError(RuntimeError):
    """Nothing was run, so the same code can safely be sent again."""


@dataclass(frozen=True)
class _Run:
    pid: int
    user: RunUser | None

    def alive(self) -> bool:
        if self.user is not None:
            return process_uid(self.pid) == self.user.uid
        try:
            os.kill(self.pid, 0)
        except ProcessLookupError:
            return False
        return True

    def stop(self) -> None:
        """Stop the run and everything it started."""
        if self.user is not None:
            kill_processes(self.user.uid)
            return
        try:
            os.killpg(self.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


class Runner:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._files = FileArtifacts(settings)
        self._data = SavedData(settings)
        self._users: RunUsers | None = None
        self._users_lock = threading.Lock()
        if settings.isolate_sessions:
            if not can_isolate():
                raise RuntimeError(
                    "ISOLATE_SESSIONS needs the executor to run as root with the "
                    "capabilities listed in deploy/compose.yaml"
                )
            self._users = RunUsers()
            self._users.verify()
            self._files.make_private()
        else:
            logger.warning(
                "ISOLATE_SESSIONS is off: executed code can reach the files of "
                "every run. Do not use this with more than one tenant."
            )
        self._loader = Loader(
            {
                "artifacts_dir": settings.artifacts_dir,
                "wotbot_url": settings.wotbot_url,
                "file_settings": settings.model_dump(
                    include={
                        "artifact_max_bytes",
                        "artifact_max_files_per_execution",
                        "artifact_max_execution_bytes",
                    }
                ),
                "saved_data_max_bytes": settings.saved_data_max_bytes,
                "file_max_bytes": max(
                    settings.artifact_max_bytes, settings.saved_data_max_bytes
                ),
                "run_memory_bytes": settings.run_memory_mb * 1024 * 1024,
                "run_max_processes": settings.run_max_processes,
            }
        )
        slots = settings.max_concurrent_runs
        self._slots = asyncio.Semaphore(slots)
        # Long analyses must not keep virtual Things from answering.
        self._chat_slots = asyncio.Semaphore(slots - settings.reserved_handler_runs)
        self._threads = ThreadPoolExecutor(slots, thread_name_prefix="run")
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._session_counts: Counter[str] = Counter()
        self._running: dict[str, tuple[str | None, _Run]] = {}

    async def start(self) -> None:
        await asyncio.to_thread(self._loader.start)

    @property
    def active_count(self) -> int:
        return len(self._running)

    async def execute(
        self,
        session_id: str | None,
        code: str,
        *,
        wot_token: str | None = None,
        owner: str | None = None,
        abandoned: Callable[[], Awaitable[bool]] | None = None,
    ) -> dict[str, Any]:
        """Run code, and publish what it exports for ``owner``.

        With a session it can use and leave saved data. Without one, as for the
        handlers of virtual Things, it keeps nothing and may use every slot.
        """
        async with self._session(session_id), self._slot(chat=session_id is not None):
            if abandoned is not None and await abandoned():
                raise NotStartedError("The caller is gone. Nothing was run.")
            execution_id = uuid4().hex
            work = asyncio.get_running_loop().run_in_executor(
                self._threads,
                self._run,
                execution_id,
                session_id,
                code,
                wot_token,
                owner,
            )
            try:
                return await asyncio.shield(work)
            except asyncio.CancelledError:
                # Nobody is waiting for it any more. It keeps its slot and folder
                # until it has ended.
                if execution_id in self._running:
                    await asyncio.to_thread(self._running[execution_id][1].stop)
                await asyncio.wait([work])
                raise

    async def delete_session(self, session_id: str) -> None:
        """Stop what the chat runs and delete what it saved."""
        for running, run in list(self._running.values()):
            if running == session_id:
                await asyncio.to_thread(run.stop)
        async with self._session(session_id):
            await asyncio.to_thread(self._data.delete, session_id)

    def cleanup(self) -> None:
        self._files.cleanup()
        self._data.cleanup(set(self._session_locks))
        cutoff = time.time() - self._settings.artifacts_ttl_seconds
        for path in Path(self._settings.artifacts_dir).iterdir():
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)

    async def close(self) -> None:
        for _, run in list(self._running.values()):
            await asyncio.to_thread(run.stop)
        await asyncio.to_thread(self._threads.shutdown)
        await asyncio.to_thread(self._loader.stop)

    @asynccontextmanager
    async def _session(self, session_id: str | None) -> AsyncIterator[None]:
        """One run per chat at a time: they share its saved data."""
        if session_id is None:
            yield
            return
        lock = self._session_locks.setdefault(session_id, asyncio.Lock())
        self._session_counts[session_id] += 1
        try:
            async with lock:
                yield
        finally:
            self._session_counts[session_id] -= 1
            if not self._session_counts[session_id]:
                del self._session_counts[session_id], self._session_locks[session_id]

    @asynccontextmanager
    async def _slot(self, *, chat: bool) -> AsyncIterator[None]:
        taken: list[asyncio.Semaphore] = []
        try:
            try:
                async with asyncio.timeout(self._settings.run_wait_seconds):
                    for slots in [self._chat_slots] * chat + [self._slots]:
                        await slots.acquire()
                        taken.append(slots)
            except TimeoutError:
                raise NotStartedError(
                    "The code executor is busy. Nothing was run. Try again shortly."
                ) from None
            yield
        finally:
            for slots in taken:
                slots.release()

    def _run(
        self,
        execution_id: str,
        session_id: str | None,
        code: str,
        wot_token: str | None,
        owner: str | None,
    ) -> dict[str, Any]:
        started_at = time.time()
        stage = self._files.stage_dir(execution_id)
        user = None
        try:
            try:
                user = self._acquire_user()
                self._files.prepare_stage(execution_id, user)
                saved = (
                    None
                    if session_id is None
                    else self._data.lend(session_id, owner, stage)
                )
                connection, pid = self._loader.fork(user)
            except (OSError, RuntimeError) as exc:
                logger.exception("A run could not start")
                raise NotStartedError(
                    "The code executor could not start the code. Nothing was run."
                ) from exc
            run = _Run(pid, user)
            self._running[execution_id] = (session_id, run)
            request = {
                "code": code,
                "execution_id": execution_id,
                "wot_token": wot_token,
                "saved": saved,
            }
            with connection:
                try:
                    result = self._communicate(connection, run, request)
                finally:
                    # Nothing may change its files once they are checked.
                    run.stop()
            published = self._publish(execution_id, result, owner)
            if session_id is not None:
                if published["ok"]:
                    published["not_saved"] = self._keep_data(
                        session_id, owner, stage, result, started_at
                    )
                published["saved_data"], published["saved_data_until"] = (
                    self._data.describe(session_id, owner)
                )
            return published
        finally:
            self._running.pop(execution_id, None)
            self._files.discard(execution_id)
            if self._users is not None and user is not None:
                with self._users_lock:
                    self._users.release(user)

    def _keep_data(
        self,
        session_id: str,
        owner: str | None,
        stage: Path,
        result: dict[str, Any],
        started_at: float,
    ) -> list[str]:
        """Save what the run left. Returns the names of what is not saved."""
        saved, left_out = result.get("saved"), result.get("not_saved")
        saved = saved if isinstance(saved, dict) else {}
        left_out = left_out if isinstance(left_out, list) else []
        try:
            self._data.keep(
                session_id, owner, stage, saved, result.get("loaded"), started_at
            )
        except (OSError, ValueError):
            # The run itself succeeded, and its device actions happened.
            logger.exception("The data of a run could not be saved")
            left_out = [*left_out, *saved]
        return [name for name in left_out if valid_name(name)]

    def _acquire_user(self) -> RunUser | None:
        if self._users is None:
            return None
        with self._users_lock:
            return self._users.acquire()

    def _communicate(
        self, connection: Connection, run: _Run, request: dict[str, Any]
    ) -> dict[str, Any]:
        timeout = self._settings.execution_timeout_seconds
        deadline = time.monotonic() + timeout
        memory_kills = _memory_kills()
        try:
            connection.send_bytes(json.dumps(request).encode())
            while not connection.poll(_POLL_SECONDS):
                if time.monotonic() > deadline:
                    return _failure(
                        f"Code execution timed out after {timeout} seconds. "
                        + _CHECK_DEVICES
                    )
                if not run.alive() and not connection.poll(0):
                    raise EOFError
            # Executed code can write to this pipe, so never unpickle from it.
            result = json.loads(connection.recv_bytes(_MAX_RESULT_BYTES))
            if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
                raise ValueError("The run's answer is not a result")
            return result
        except (EOFError, OSError, ValueError, RecursionError):
            reason = (
                "The code was stopped because the executor ran out of memory. "
                if _memory_kills() > memory_kills
                else "The process running the code ended unexpectedly. "
            )
            return _failure(reason + _CHECK_DEVICES)

    def _publish(
        self, execution_id: str, result: dict[str, Any], owner: str | None
    ) -> dict[str, Any]:
        published: dict[str, Any] = {
            "ok": result["ok"],
            "error": result.get("error"),
            "stdout": result.get("stdout") or "",
            "wot_calls": result.get("wot_calls") or [],
            "images": [],
            "plotly": [],
            "files": [],
        }
        if result["ok"]:
            for kind in ("images", "plotly"):
                published[kind] = self._files.publish_previews(
                    execution_id, result.get(kind) or [], owner=owner
                )
            published["files"] = self._files.publish(
                execution_id, result.get("files") or [], owner=owner
            )
        return published


def _failure(error: str) -> dict[str, Any]:
    return {"ok": False, "error": error}


def _memory_kills() -> int:
    """How often the kernel stopped a process of this container for memory."""
    try:
        events = Path("/sys/fs/cgroup/memory.events").read_text().split()
        return int(events[events.index("oom_kill") + 1])
    except (OSError, ValueError, IndexError):
        return 0
