"""Executed code cannot reach the executor's secrets or its server process."""

import asyncio
import os
import subprocess
import sys
import textwrap

import pytest

from code_executor.processes import sandbox_environment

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
def test_runs_see_nothing_of_the_server_environment(with_runner, monkeypatch):
    monkeypatch.setenv("INTERNAL_API_KEY", "server-only-secret")

    async def exercise(runner):
        # The environment as the loader started; /proc/self/environ is unreadable.
        return await runner.execute(
            None, "import os\nprint(sorted(os.environ), list(os.environ.values()))"
        )

    result = with_runner(exercise)
    assert result["ok"], result
    assert "INTERNAL_API_KEY" not in result["stdout"]
    assert "server-only-secret" not in result["stdout"]


@linux_only
def test_code_cannot_read_the_hardened_server_and_leftovers_are_reaped(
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
        from code_executor.runner import Runner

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
            runner = Runner(Settings(_env_file=None, artifacts_dir={str(tmp_path / "a")!r}))
            try:
                probe = await runner.execute(
                    "isolation",
                    f"for part in ('environ', 'mem', 'cmdline'):\\n"
                    f"    try:\\n"
                    f"        open('/proc/{{server}}/' + part, 'rb').read(64)\\n"
                    f"        print(part, 'readable')\\n"
                    f"    except OSError as exc:\\n"
                    f"        print(part, type(exc).__name__)",
                )
                for _ in range(5):
                    assert (await runner.execute(None, "import subprocess; subprocess.Popen(['sleep', '0.1'], start_new_session=True)"))["ok"]
                await asyncio.sleep(1)
                reap_children()
                return probe, zombies()
            finally:
                await runner.close()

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
def test_code_cannot_read_a_run_of_the_same_user(with_runner):
    # Without a user per run, all share one. A run holds its token while it
    # works, so its memory must stay unreadable, like that of the loader.
    async def exercise(runner):
        victim = asyncio.create_task(
            runner.execute("victim", "import time; time.sleep(2)")
        )
        while not runner._running:
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.5)
        [(_, run)] = runner._running.values()
        probe = await runner.execute(
            "attacker",
            f"for pid in ({run.pid}, {runner._loader.pid}):\n"
            f"    for part in ('environ', 'mem'):\n"
            f"        try:\n"
            f"            open(f'/proc/{{pid}}/{{part}}', 'rb').read(64)\n"
            f"            print(part, 'readable')\n"
            f"        except OSError as exc:\n"
            f"            print(part, type(exc).__name__)",
        )
        await victim
        return probe

    probe = with_runner(exercise)
    assert probe["ok"], probe
    if os.geteuid() == 0:
        pytest.skip("root may read every process")
    assert probe["stdout"].count("PermissionError") == 4, probe["stdout"]
