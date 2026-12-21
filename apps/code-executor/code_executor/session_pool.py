"""Manages a pool of isolated Python processes, one per chat session."""

from __future__ import annotations

import asyncio
import json
import logging
import multiprocessing as mp
import os
import time
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from code_executor.constants import SESSION_WATCHDOG_GRACE_SECONDS
from code_executor.file_artifacts import FileArtifacts
from code_executor.models import Settings
from code_executor.processes import pid_is_alive, start_worker, terminate_pid
from code_executor.session_users import (
    SessionUser,
    SessionUsers,
    can_isolate,
    process_uid,
)

logger = logging.getLogger(__name__)


@dataclass
class _SessionEntry:
    worker_pid: int
    parent_conn: mp.connection.Connection
    # The Unix user its code runs as, if sessions are isolated.
    user: SessionUser | None = None
    last_used: float = field(default_factory=time.time)
    execution_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class SessionPool:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._sessions: dict[str, _SessionEntry] = {}
        self._lock = asyncio.Lock()
        self._artifacts_dir = settings.artifacts_dir
        self._file_store = FileArtifacts(settings)
        self._users: SessionUsers | None = None
        if settings.isolate_sessions:
            if not can_isolate():
                raise RuntimeError(
                    "ISOLATE_SESSIONS needs the executor to run as root with the "
                    "capabilities listed in deploy/compose.yaml"
                )
            self._users = SessionUsers()
            self._users.verify()
            self._file_store.make_private()
        else:
            logger.warning(
                "ISOLATE_SESSIONS is off: executed code can reach the files of "
                "every session. Do not use this with more than one tenant."
            )

    def _get_or_create_session(self, session_id: str) -> _SessionEntry:
        if session_id in self._sessions:
            return self._sessions[session_id]

        if len(self._sessions) >= self._settings.max_sessions:
            raise RuntimeError(
                f"Maximum number of sessions ({self._settings.max_sessions}) reached"
            )

        logger.info("Creating isolated process session for %s", session_id)

        user = self._users.acquire() if self._users else None
        try:
            parent_conn, worker_pid = self._start_worker(user)
        except BaseException:
            self._release_user(user)
            raise

        entry = _SessionEntry(worker_pid=worker_pid, parent_conn=parent_conn, user=user)
        self._sessions[session_id] = entry
        return entry

    def _start_worker(
        self, user: SessionUser | None
    ) -> tuple[mp.connection.Connection, int]:
        return start_worker(
            {
                "artifacts_dir": self._artifacts_dir,
                "wotbot_url": self._settings.wotbot_url,
                "execution_timeout_seconds": self._settings.execution_timeout_seconds,
                "file_settings": self._settings.model_dump(
                    include={
                        "artifacts_ttl_seconds",
                        "file_artifacts_ttl_seconds",
                        "artifact_max_bytes",
                        "artifact_max_files_per_execution",
                        "artifact_max_execution_bytes",
                    }
                ),
            },
            user,
        )

    def _release_user(self, user: SessionUser | None) -> None:
        if self._users is not None and user is not None:
            self._users.release(user)

    def _worker_is_available(self, session_id: str, entry: _SessionEntry) -> bool:
        if pid_is_alive(entry.worker_pid):
            return True

        logger.warning("Worker process for session %s is dead, recreating", session_id)
        try:
            entry.parent_conn.close()
        except Exception:
            pass
        del self._sessions[session_id]
        self._release_user(entry.user)
        return False

    async def execute(
        self,
        session_id: str,
        code: str,
        *,
        wot_token: str | None = None,
        owner: str | None = None,
    ) -> dict[str, Any]:
        """Execute code in the isolated session process, return artifacts and stdout.

        What it publishes belongs to ``owner``.
        """
        while True:
            async with self._lock:
                entry = self._get_or_create_session(session_id)
            async with entry.execution_lock:
                async with self._lock:
                    # Check liveness only after the preceding execution has
                    # reported its promoted worker PID and released this lock.
                    if self._sessions.get(session_id) is not entry:
                        continue
                    if not self._worker_is_available(session_id, entry):
                        continue
                return await self._execute_entry(entry, code, wot_token, owner)

    async def _execute_entry(
        self,
        entry: _SessionEntry,
        code: str,
        wot_token: str | None = None,
        owner: str | None = None,
    ) -> dict[str, Any]:
        entry.last_used = time.time()
        execution_id = uuid4().hex
        self._file_store.prepare_stage(execution_id, entry.user)
        communication = asyncio.create_task(
            self._communicate(entry, code, execution_id, wot_token)
        )
        try:
            cancellation = None
            while True:
                try:
                    result = await asyncio.shield(communication)
                    break
                except asyncio.CancelledError as exc:
                    if communication.cancelled():
                        raise
                    # Repeated cancellation must also leave the pipe exchange
                    # running until it can be drained under the session lock.
                    cancellation = exc
                except Exception:
                    if cancellation is not None:
                        raise cancellation
                    raise
            next_worker_pid = result.pop("worker_pid", None)
            if next_worker_pid and self._is_worker_of(entry, next_worker_pid):
                entry.worker_pid = next_worker_pid
            if cancellation is not None:
                raise cancellation
            published = {"files": [], "images": [], "plotly": []}
            if result.get("ok") is True:
                store = self._file_store
                for kind in ("images", "plotly"):
                    published[kind] = store.publish_previews(
                        execution_id, result.get(kind) or [], owner=owner
                    )
                published["files"] = store.publish(
                    execution_id, result.get("files") or [], owner=owner
                )
            result.update(published)
        finally:
            self._file_store.discard(execution_id)
            entry.last_used = time.time()

        if not isinstance(result.get("ok"), bool):
            raise RuntimeError(
                result.get("error") or "Code execution returned no status"
            )

        if result.get("ok") and result.get("available_data"):
            result["available_data_until"] = (
                entry.last_used + self._settings.idle_timeout_seconds
            )
        return result

    @staticmethod
    def _is_worker_of(entry: _SessionEntry, pid: Any) -> bool:
        """Whether a worker may name ``pid`` as its successor.

        The server later stops that process, so code must not be able to point
        it at the server or at another session.
        """
        if not isinstance(pid, int):
            return False
        return entry.user is None or process_uid(pid) == entry.user.uid

    async def _communicate(
        self,
        entry: _SessionEntry,
        code: str,
        execution_id: str,
        wot_token: str | None = None,
    ) -> dict[str, Any]:
        timeout = self._settings.execution_timeout_seconds
        watchdog_timeout = timeout + SESSION_WATCHDOG_GRACE_SECONDS
        loop = asyncio.get_event_loop()

        def _send_and_receive() -> dict[str, Any]:
            entry.parent_conn.send((code, execution_id, wot_token))
            if not entry.parent_conn.poll(watchdog_timeout):
                raise TimeoutError(
                    "Code execution session became unresponsive while waiting "
                    "for a result"
                )
            # Executed code can write to this pipe, so never unpickle from it.
            result = json.loads(entry.parent_conn.recv_bytes())
            if not isinstance(result, dict):
                raise ValueError("The worker's answer is not an object")
            return result

        try:
            return await loop.run_in_executor(None, _send_and_receive)
        except TimeoutError:
            await self.shutdown_by_entry(entry)
            raise RuntimeError(
                "Code execution session became unresponsive after "
                f"{watchdog_timeout} seconds."
            ) from None
        except (EOFError, OSError, ValueError, RecursionError):
            await self.shutdown_by_entry(entry)
            raise RuntimeError(
                "Code execution session crashed. Please try again."
            ) from None

    async def shutdown(self, session_id: str) -> None:
        async with self._lock:
            entry = self._sessions.pop(session_id, None)
        if entry:
            logger.info("Removed session %s", session_id)
            # Waiting for the worker must not block the collector that reaps it.
            await asyncio.to_thread(self._shutdown_entry, entry)

    async def shutdown_by_entry(self, entry: _SessionEntry) -> None:
        async with self._lock:
            for session_id, session_entry in list(self._sessions.items()):
                if session_entry is entry:
                    del self._sessions[session_id]
                    logger.info("Removed session %s", session_id)
                    break
            else:
                return
        await asyncio.to_thread(self._shutdown_entry, entry)

    def _shutdown_entry(self, entry: _SessionEntry) -> None:
        try:
            entry.parent_conn.send(None)
        except Exception:
            pass
        finally:
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if not pid_is_alive(entry.worker_pid):
                    break
                time.sleep(0.05)
            if entry.user is None:
                terminate_pid(entry.worker_pid)
            try:
                entry.parent_conn.close()
            except Exception:
                pass
            self._release_user(entry.user)

    async def cleanup_idle(self) -> None:
        now = time.time()
        async with self._lock:
            to_remove = [
                sid
                for sid, entry in self._sessions.items()
                if not entry.execution_lock.locked()
                and now - entry.last_used > self._settings.idle_timeout_seconds
            ]
            # Detach the checked entries together. Once the first shutdown yields,
            # a new request can start another session with any of these IDs.
            retired = [self._sessions.pop(sid) for sid in to_remove]
        await asyncio.gather(
            *(asyncio.to_thread(self._shutdown_entry, entry) for entry in retired)
        )

    def cleanup_old_artifacts(self) -> None:
        self._file_store.cleanup()
        now = time.time()
        ttl = self._settings.artifacts_ttl_seconds
        try:
            for f in os.listdir(self._artifacts_dir):
                filepath = os.path.join(self._artifacts_dir, f)
                if os.path.isfile(filepath):
                    age = now - os.path.getmtime(filepath)
                    if age > ttl:
                        os.remove(filepath)
        except OSError:
            pass

    async def shutdown_all(self) -> None:
        async with self._lock:
            session_ids = list(self._sessions.keys())
        for sid in session_ids:
            await self.shutdown(sid)

    @property
    def active_count(self) -> int:
        return len(self._sessions)
