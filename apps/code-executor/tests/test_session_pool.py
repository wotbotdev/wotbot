import asyncio
import threading
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from code_executor.models import Settings
from code_executor.session_pool import SessionPool, _SessionEntry


class SessionConcurrencyTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.pool = SessionPool(Settings(_env_file=None, artifacts_dir=root))
        self.entry = _SessionEntry(worker_pid=11, parent_conn=Mock())
        self.pool._sessions["shared"] = self.entry

    async def test_variable_hint_expires_at_the_session_idle_deadline(self):
        result = {"ok": True, "stdout": "", "available_data": {"rows": "list[2]"}}
        self.pool._settings.idle_timeout_seconds = 42
        with patch.object(self.pool, "_communicate", return_value=result):
            reply = await self.pool._execute_entry(self.entry, "rows = [1, 2]")
        self.assertEqual(reply["available_data_until"], self.entry.last_used + 42)

    async def test_worker_shutdown_allows_collection_and_other_requests(self):
        collecting = threading.Event()
        loop = asyncio.get_running_loop()
        started = asyncio.Event()

        def wait_for_collection(entry):
            loop.call_soon_threadsafe(started.set)
            self.assertTrue(collecting.wait(2))

        with patch.object(
            self.pool, "_shutdown_entry", side_effect=wait_for_collection
        ):
            shutdown = asyncio.create_task(self.pool.shutdown("shared"))
            await started.wait()
            self.assertFalse(self.pool._lock.locked())
            self.assertNotIn("shared", self.pool._sessions)
            collecting.set()
            await shutdown

    async def test_idle_workers_are_detached_before_shutdown_yields(self):
        second = _SessionEntry(worker_pid=12, parent_conn=Mock())
        self.pool._sessions["second"] = second
        self.entry.last_used = second.last_used = 0
        retired = []

        def shutdown(entry):
            self.assertEqual(self.pool.active_count, 0)
            retired.append(entry.worker_pid)

        with patch.object(self.pool, "_shutdown_entry", side_effect=shutdown):
            await self.pool.cleanup_idle()
        self.assertCountEqual(retired, [11, 12])

    async def test_request_during_worker_handoff_keeps_the_same_session(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def communicate(entry, code, execution_id, wot_token=None):
            if code == "first":
                started.set()
                await release.wait()
            else:
                self.assertEqual(entry.worker_pid, 22)
            return {"ok": True, "stdout": code, "worker_pid": 22}

        with (
            patch.object(self.pool, "_communicate", side_effect=communicate),
            patch(
                "code_executor.session_pool.pid_is_alive",
                side_effect=lambda pid: pid == 22 or not started.is_set(),
            ),
            patch(
                "code_executor.session_pool.start_worker",
                side_effect=AssertionError(
                    "The promoted worker is still handling this session"
                ),
            ),
        ):
            first = asyncio.create_task(self.pool.execute("shared", "first"))
            await started.wait()
            second = asyncio.create_task(self.pool.execute("shared", "second"))
            await asyncio.sleep(0)
            release.set()
            results = await asyncio.gather(first, second, return_exceptions=True)

        self.assertEqual([result["stdout"] for result in results], ["first", "second"])
        self.entry.parent_conn.close.assert_not_called()

    async def test_repeated_cancellation_drains_result_before_admitting_next_run(self):
        started, release = asyncio.Event(), asyncio.Event()
        communication_cancelled = []

        async def communicate(entry, code, execution_id, wot_token=None):
            if code == "first":
                file = self.pool._file_store.save(
                    execution_id, "partial", filename="data.txt"
                )
                started.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    communication_cancelled.append(True)
                    raise
                return {"ok": True, "files": [file], "worker_pid": 22}
            self.assertTrue(release.is_set(), "The previous exchange must finish first")
            self.assertEqual(entry.worker_pid, 22)
            return {"ok": True, "stdout": "second"}

        with (
            patch.object(self.pool, "_communicate", side_effect=communicate),
            patch("code_executor.session_pool.pid_is_alive", return_value=True),
        ):
            first = asyncio.create_task(self.pool.execute("shared", "first"))
            await started.wait()
            first.cancel()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            first.cancel()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            second = asyncio.create_task(self.pool.execute("shared", "second"))
            await asyncio.sleep(0)
            release.set()
            results = await asyncio.gather(first, second, return_exceptions=True)

        self.assertIsInstance(results[0], asyncio.CancelledError)
        self.assertEqual(results[1]["stdout"], "second")
        self.assertEqual(communication_cancelled, [])
        self.assertEqual(list((self.pool._file_store.root / ".files").iterdir()), [])
        self.assertEqual(list((self.pool._file_store.root / ".staging").iterdir()), [])
