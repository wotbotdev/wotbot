"""Saved data, limits and recovery of runs, with real processes."""

import asyncio
import os
import sys
import time

import pytest

from code_executor.runner import NotStartedError

linux_only = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Relies on Linux resource limits"
)


def _types(result):
    return {name: entry["type"] for name, entry in result["saved_data"].items()}


def test_plain_data_is_saved_and_nothing_else_carries_over(with_runner):
    async def exercise(runner):
        first = await runner.execute(
            "chat",
            "import math\n"
            "df = pd.DataFrame({'a': [1, 2]})\n"
            "column = df['a']; grid = np.zeros((2, 3)); pair = (1, 2)\n"
            "record = {'a': 1}; rows = [1]\n"
            "text = 'x'; empty = []; _hidden = [1]\n"
            "class Custom(list): pass\n"
            "custom = Custom([1]); broken = [lambda: 0]\n"
            "class Meta(type):\n"
            "    def __eq__(self, other): raise SystemExit('compared')\n"
            "class Odd(metaclass=Meta): pass\n"
            "odd = Odd()",
        )
        assert first["ok"], first
        assert _types(first) == {
            "df": "DataFrame(2, 1)",
            "column": "Series(2,)",
            "grid": "ndarray(2, 3)",
            "pair": "tuple[2]",
            "record": "dict[1]",
            "rows": "list[1]",
        }
        assert first["not_saved"] == ["broken"]

        plain = await runner.execute("chat", "print(df)")
        assert plain["error"] == "NameError: name 'df' is not defined"
        assert "df = load('df')" in plain["stdout"]
        assert _types(plain) == _types(first)

        used = await runner.execute("chat", "print(load('df')['a'].sum())")
        assert used["stdout"] == "3\n"
        for session, owner in (("other", None), ("chat", "another-tenant")):
            other = await runner.execute(session, "load('df')", owner=owner)
            assert "No saved data named 'df' (saved: nothing)" in other["error"]
            assert other["saved_data"] == {}
        # Handlers of virtual Things keep nothing.
        handler = await runner.execute(None, "rows = [1]; load('rows')")
        assert "saved_data" not in handler
        assert handler["error"] == "NameError: name 'load' is not defined"

    with_runner(exercise)


def test_saved_data_knows_its_age_and_only_success_changes_it(with_runner):
    async def exercise(runner):
        first = await runner.execute("chat", "rows = [1, 2]")
        original = first["saved_data"]["rows"]
        same = await runner.execute("chat", "rows = load('rows'); total = [sum(rows)]")
        assert same["saved_data"]["rows"] == original
        # Calculated now, from data fetched then.
        total = same["saved_data"]["total"]
        assert total["saved_at"] > original["saved_at"]
        assert total["data_from"] == original["data_from"]

        failed = await runner.execute(
            "chat", "rows = load('rows'); rows.append(3); new = [1]; 1 / 0"
        )
        assert failed["saved_data"] == same["saved_data"]
        changed = await runner.execute("chat", "rows = load('rows'); rows.append(3)")
        assert changed["saved_data"]["rows"]["type"] == "list[3]"

    with_runner(exercise)


def test_saved_data_survives_a_restart_and_ends_with_its_retention(
    tmp_path, with_runner
):
    async def save(runner):
        assert (await runner.execute("chat", "rows = [1]"))["ok"]
        assert (await runner.execute("deleted", "rows = [1]"))["ok"]
        await runner.delete_session("deleted")

    async def load(runner):
        assert (await runner.execute("chat", "print(load('rows'))"))["ok"]
        assert not (await runner.execute("deleted", "load('rows')"))["ok"]
        runner.cleanup()
        folders = list((tmp_path / "artifacts" / ".data").iterdir())
        assert len(folders) == 1
        for index in folders[0].glob("*/index.json"):
            os.utime(index, (time.time() - 604801,) * 2)
        assert not (await runner.execute("chat", "load('rows')"))["ok"]
        runner.cleanup()
        assert list((tmp_path / "artifacts" / ".data").iterdir()) == []

    with_runner(save)
    with_runner(load)


def test_new_data_replaces_the_oldest_when_a_chat_is_full(tmp_path, with_runner):
    async def exercise(runner):
        for name in ("a", "b"):
            await runner.execute("chat", f"{name} = np.zeros(50_000)")
        third = await runner.execute("chat", "c = np.zeros(50_000)")
        assert list(third["saved_data"]) == ["c", "b"]
        assert len(list((tmp_path / "artifacts" / ".data").glob("*/*/*.pkl"))) == 2
        large = await runner.execute("chat", "large = np.zeros(500_000); d = [1]")
        assert large["ok"]
        assert large["not_saved"] == ["large"]
        assert list(large["saved_data"]) == ["d", "c", "b"]

    with_runner(exercise, saved_data_max_bytes=1_000_000)


def test_data_a_run_reports_wrongly_is_refused_but_the_run_counts(
    tmp_path, with_runner
):
    async def exercise(runner):
        result = await runner.execute(
            "chat",
            "import json, os, gc\n"
            "from multiprocessing.connection import Connection\n"
            "[conn] = [o for o in gc.get_objects() if isinstance(o, Connection)\n"
            "          and not o.closed]\n"
            "conn.send_bytes(json.dumps({'ok': True, 'stdout': 'x',\n"
            "    'saved': {'../../escape': 'list[1]'}}).encode())\n"
            "os._exit(0)",
        )
        assert result["ok"] is True
        assert result["saved_data"] == {}
        assert list(tmp_path.rglob("*escape*")) == []

    with_runner(exercise)


def test_runs_do_not_share_state_or_random_numbers(with_runner):
    async def exercise(runner):
        runs = [runner.execute(None, "print(np.random.rand())") for _ in range(4)]
        numbers = {result["stdout"] for result in await asyncio.gather(*runs)}
        assert len(numbers) == 4
        await runner.execute(None, "pd.DataFrame = None; plt.rcParams['font.size'] = 3")
        after = await runner.execute(
            None, "print(pd.DataFrame is None, plt.rcParams['font.size'])"
        )
        assert after["stdout"] == "False 10.0\n"

    with_runner(exercise)


def test_runs_of_one_chat_wait_for_each_other(with_runner):
    async def exercise(runner):
        await runner.execute("chat", "rows = [0]")
        add = "import time; rows = load('rows'); time.sleep(0.1); rows.append(1)"
        await asyncio.gather(*(runner.execute("chat", add) for _ in range(3)))
        result = await runner.execute("chat", "print(load('rows'))")
        assert result["stdout"] == "[0, 1, 1, 1]\n"
        assert runner._session_locks == {}

    with_runner(exercise)


def test_a_dead_loader_is_replaced(with_runner):
    async def exercise(runner):
        os.kill(runner._loader.pid, 9)
        assert (await runner.execute(None, "print(1)"))["stdout"] == "1\n"

    with_runner(exercise)


def test_nothing_runs_for_a_caller_that_is_gone(tmp_path, with_runner):
    marker = tmp_path / "ran"

    async def gone():
        return True

    async def exercise(runner):
        with pytest.raises(NotStartedError):
            await runner.execute("chat", f"open({str(marker)!r}, 'w')", abandoned=gone)

    with_runner(exercise)
    assert not marker.exists()


def test_deleting_a_chat_stops_its_run_and_keeps_nothing(tmp_path, with_runner):
    async def exercise(runner):
        run = asyncio.create_task(
            runner.execute("chat", "import time; rows = [1]; time.sleep(20)")
        )
        while not runner._running:
            await asyncio.sleep(0.05)
        started = time.monotonic()
        await runner.delete_session("chat")
        assert (await run)["ok"] is False
        assert time.monotonic() - started < 5
        assert list((tmp_path / "artifacts" / ".data").iterdir()) == []

    with_runner(exercise)


@linux_only
def test_a_run_stops_at_its_own_memory_limit(with_runner):
    async def exercise(runner):
        result = await runner.execute("chat", "large = np.ones(100 * 2**20 // 8)")
        assert "MemoryError" in result["error"]
        assert (await runner.execute("chat", "small = np.ones(10)"))["ok"]

    with_runner(exercise, run_memory_mb=64)


@pytest.mark.needs_root
def test_a_run_stops_at_its_own_process_limit(with_runner):
    async def exercise(runner):
        result = await runner.execute(
            "chat",
            "import subprocess\n"
            "started = 0\n"
            "try:\n"
            "    while started < 50:\n"
            "        subprocess.Popen(['sleep', '20']); started += 1\n"
            "except BlockingIOError:\n"
            "    print(started)",
        )
        assert result["stdout"] == "7\n"

    with_runner(exercise, isolate_sessions=True, run_max_processes=8)
