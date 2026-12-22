"""Executed code cannot reach the executor's secrets or its server process."""

import asyncio
import subprocess
import sys
import textwrap

import pytest

from code_executor.models import Settings
from code_executor.processes import sandbox_environment
from code_executor.session_pool import SessionPool

linux_only = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Relies on Linux /proc and prctl"
)


def test_code_sees_only_an_allowlisted_environment():
    environment = sandbox_environment(
        {
            "PATH": "/usr/bin",
            "LC_ALL": "C.UTF-8",
            "INTERNAL_API_KEY": "secret",
            "REGISTRY_DATABASE_URL": "postgresql://secret",
            "ANYTHING_ELSE": "secret",
        }
    )
    assert environment == {"PATH": "/usr/bin", "LC_ALL": "C.UTF-8"}


@linux_only
def test_workers_start_fresh_without_the_server_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / "matplotlib"))
    monkeypatch.setenv("INTERNAL_API_KEY", "server-only-secret")
    # The worker's environment as it was started (its /proc/self/environ is
    # unreadable: workers are not dumpable).
    probe = "import os\nprint(sorted(os.environ), list(os.environ.values()))"

    async def run():
        pool = SessionPool(
            Settings(_env_file=None, artifacts_dir=str(tmp_path / "artifacts"))
        )
        try:
            return await pool.execute("isolation", probe)
        finally:
            await pool.shutdown_all()

    result = asyncio.run(run())
    assert result["ok"], result
    assert "INTERNAL_API_KEY" not in result["stdout"]
    assert "server-only-secret" not in result["stdout"]


@linux_only
def test_code_cannot_read_the_hardened_server_and_retired_workers_are_reaped(
    tmp_path,
):
    # A separate interpreter plays the server: hardening is process-wide.
    script = textwrap.dedent(
        f"""
        import asyncio, os
        os.environ["INTERNAL_API_KEY"] = "server-only-secret"
        os.environ["MPLCONFIGDIR"] = {str(tmp_path / "matplotlib")!r}
        from code_executor.models import Settings
        from code_executor.processes import harden_server_process, reap_children
        from code_executor.session_pool import SessionPool

        harden_server_process()
        server = os.getpid()

        def zombies():
            found = []
            for pid in filter(str.isdigit, os.listdir("/proc")):
                try:
                    stat = open(f"/proc/{{pid}}/stat").read().rsplit(")", 1)[1].split()
                except OSError:
                    continue
                if stat[0] == "Z" and int(stat[1]) == server:
                    found.append(pid)
            return found

        async def run():
            pool = SessionPool(Settings(_env_file=None, artifacts_dir={str(tmp_path / "a")!r}))
            try:
                probe = await pool.execute(
                    "isolation",
                    f"for part in ('environ', 'mem', 'cmdline'):\\n"
                    f"    try:\\n"
                    f"        open('/proc/{{server}}/' + part, 'rb').read(64)\\n"
                    f"        print(part, 'readable')\\n"
                    f"    except OSError as exc:\\n"
                    f"        print(part, type(exc).__name__)",
                )
                for _ in range(5):
                    assert (await pool.execute("isolation", "x = 1"))["ok"]
                await asyncio.sleep(0.5)
                reap_children()
                return probe, zombies()
            finally:
                await pool.shutdown_all()

        probe, left = asyncio.run(run())
        print(probe["stdout"])
        print("zombies", left)
        """
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    out = completed.stdout
    assert "environ PermissionError" in out
    assert "mem PermissionError" in out
    assert "server-only-secret" not in out
    assert "zombies []" in out


@linux_only
def test_code_cannot_read_the_worker_of_another_session(tmp_path, monkeypatch):
    # Each worker holds its session's run token while code runs; code of
    # another session (same user) must not reach its memory or environment.
    monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / "matplotlib"))

    async def run():
        pool = SessionPool(
            Settings(_env_file=None, artifacts_dir=str(tmp_path / "artifacts"))
        )
        try:
            victim = await pool.execute("victim", "import os\nprint(os.getpid())")
            pid = int(victim["stdout"].strip())
            return await pool.execute(
                "attacker",
                f"for part in ('environ', 'mem'):\n"
                f"    try:\n"
                f"        open('/proc/{pid}/' + part, 'rb').read(64)\n"
                f"        print(part, 'readable')\n"
                f"    except OSError as exc:\n"
                f"        print(part, type(exc).__name__)",
            )
        finally:
            await pool.shutdown_all()

    probe = asyncio.run(run())
    assert probe["ok"], probe
    assert "environ PermissionError" in probe["stdout"]
    assert "mem PermissionError" in probe["stdout"]
