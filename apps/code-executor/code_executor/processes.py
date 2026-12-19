"""Process lifecycle helpers for isolated execution workers."""

from __future__ import annotations

import ctypes
import json
import multiprocessing as mp
import os
import signal
import subprocess
import sys
import time
from collections.abc import Mapping
from multiprocessing.connection import Connection
from typing import Any

from code_executor.constants import SANDBOX_ENV_NAMES, SANDBOX_ENV_PREFIXES
from code_executor.session_users import SessionUser

_PR_SET_DUMPABLE = 4
_PR_SET_CHILD_SUBREAPER = 36

# Workers this process started, until they are reaped.
_workers: dict[int, subprocess.Popen] = {}


def sandbox_environment(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The allowlisted part of an environment, for processes that run code."""
    environ = os.environ if environ is None else environ
    return {
        key: value
        for key, value in environ.items()
        if key in SANDBOX_ENV_NAMES or key.startswith(SANDBOX_ENV_PREFIXES)
    }


def start_worker(
    config: dict[str, Any], user: SessionUser | None = None
) -> tuple[Connection, int]:
    """Start a session worker as a fresh interpreter with the sandbox environment.

    Unlike a fork of this server, a fresh process holds none of the server's
    memory (such as its API key), and its environment carries no secrets. With
    ``user`` it runs as that Unix user, and its files are private to it.
    Returns the connection to the worker and its pid.
    """
    parent_conn, child_conn = mp.Pipe()
    environment = sandbox_environment()
    identity: dict[str, Any] = {}
    if user is not None:
        home = str(user.home)
        environment.update(HOME=home, TMPDIR=home, MPLCONFIGDIR=f"{home}/matplotlib")
        identity = {
            "user": user.uid,
            "group": user.uid,
            "extra_groups": [],
            "umask": 0o077,
        }
    # Import the same code as this server.
    environment["PYTHONPATH"] = os.pathsep.join(path for path in sys.path if path)
    try:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "code_executor.worker",
                str(child_conn.fileno()),
                json.dumps(config),
            ],
            env=environment,
            pass_fds=(child_conn.fileno(),),
            stdin=subprocess.DEVNULL,
            **identity,
        )
    except BaseException:
        parent_conn.close()
        raise
    finally:
        child_conn.close()
    _workers[process.pid] = process
    return parent_conn, process.pid


def harden_server_process() -> None:
    """Keep code run by this server's workers away from the server itself.

    Without ``ISOLATE_SESSIONS``, executed code runs as the same user as the
    server. Marking the server non-dumpable makes its /proc entries (environment, memory) unreadable to
    other processes of that user. As a subreaper, the server adopts workers'
    successors when a retired worker exits; :func:`reap_children` collects them.
    """
    _prctl(_PR_SET_DUMPABLE, 0)
    _prctl(_PR_SET_CHILD_SUBREAPER, 1)


def harden_worker_process() -> None:
    """Keep code of other sessions away from this worker.

    Without ``ISOLATE_SESSIONS`` all workers run as the same user, and a worker
    holds its session's run token while code runs. Non-dumpable, the worker's /proc entries (memory,
    environment) are unreadable to other processes of that user, so code in
    one session cannot take another session's token. Code still reaches its
    own process through Python.
    """
    _prctl(_PR_SET_DUMPABLE, 0)


def _prctl(option: int, value: int) -> None:
    if not sys.platform.startswith("linux"):
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(option, value, 0, 0, 0) != 0:
        error = ctypes.get_errno()
        raise OSError(error, f"prctl({option}, {value}) failed: {os.strerror(error)}")


def reap_children() -> int:
    """Collect exited child processes, including adopted ones. Returns how many."""
    reaped = 0
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return reaped
        if pid == 0:
            return reaped
        reaped += 1
        process = _workers.pop(pid, None)
        if process is not None:
            process.returncode = os.waitstatus_to_exitcode(status)


def pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def terminate_pid(pid: int) -> None:
    if pid <= 0:
        return

    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not pid_is_alive(pid):
            return
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            return
        except PermissionError:
            return

        deadline = time.monotonic() + (0.5 if sig == signal.SIGTERM else 0)
        while time.monotonic() < deadline:
            if not pid_is_alive(pid):
                return
            time.sleep(0.05)
