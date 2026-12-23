"""What keeps executed code away from the server's process and environment."""

from __future__ import annotations

import ctypes
import os
import sys
from collections.abc import Mapping

from code_executor.constants import SANDBOX_ENV_NAMES, SANDBOX_ENV_PREFIXES

_PR_SET_DUMPABLE = 4
_PR_SET_CHILD_SUBREAPER = 36


def sandbox_environment(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The allowlisted part of an environment, for processes that run code."""
    environ = os.environ if environ is None else environ
    return {
        key: value
        for key, value in environ.items()
        if key in SANDBOX_ENV_NAMES or key.startswith(SANDBOX_ENV_PREFIXES)
    }


def harden_server_process() -> None:
    """Keep executed code away from the server itself.

    Non-dumpable, the server's /proc entries (environment, memory) are unreadable
    to other processes of its user, as which code runs without
    ``ISOLATE_SESSIONS``. As a subreaper, the server adopts what a run started
    and left behind; :func:`reap_children` collects it.
    """
    _prctl(_PR_SET_DUMPABLE, 0)
    _prctl(_PR_SET_CHILD_SUBREAPER, 1)


def harden_run_process() -> None:
    """Keep code of other runs away from this one, and from the loader.

    A run holds its token while code runs. Non-dumpable, its memory is unreadable
    to other processes of its user, as which all runs work without
    ``ISOLATE_SESSIONS``. Code still reaches its own process through Python.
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
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return reaped
        if pid == 0:
            return reaped
        reaped += 1
