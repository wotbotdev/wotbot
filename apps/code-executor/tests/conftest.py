import asyncio
import os
import signal

import pytest

from code_executor.models import Settings
from code_executor.run_users import can_isolate
from code_executor.runner import Runner


def pytest_configure(config):
    config.addinivalue_line("markers", "needs_root: runs code as other Unix users")


def pytest_collection_modifyitems(items):
    if can_isolate() and os.path.isdir("/proc"):
        return
    skip = pytest.mark.skip(reason="Runs get their own users only as root on Linux")
    for item in items:
        if "needs_root" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def own_settings_only(monkeypatch):
    monkeypatch.delenv("ISOLATE_SESSIONS", raising=False)


@pytest.fixture
def with_runner(tmp_path):
    """Run an async function with a started runner."""

    def start(exercise, **values):
        if values.get("isolate_sessions"):
            # The users of runs pass through the directories above the artifacts.
            for path in (tmp_path, *tmp_path.parents):
                if not path.stat().st_mode & 0o001:
                    path.chmod(path.stat().st_mode | 0o011)
        settings = Settings(
            **{
                "_env_file": None,
                "artifacts_dir": str(tmp_path / "artifacts"),
                "execution_timeout_seconds": 30,
                **values,
            }
        )

        async def run():
            runner = Runner(settings)
            try:
                await runner.start()
                return await exercise(runner)
            finally:
                await runner.close()

        return asyncio.run(run())

    return start


@pytest.fixture(autouse=True)
def end_waiting():
    """Fail a test that waits for something that never happens."""

    def stop(_signal, _frame):
        raise TimeoutError("The test took too long")

    previous = signal.signal(signal.SIGALRM, stop)
    signal.alarm(60)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, previous)
