"""The loader: a process with the libraries imported, forked for every run.

It never runs code from a request and holds no secrets: it starts as a fresh
interpreter with the sandbox environment. For each run the server sends the Unix
user and one end of a connection; the loader forks, and the child gives up all
privileges before it reads the code from that connection.
"""

from __future__ import annotations

import gc
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import traceback
from multiprocessing import Pipe
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

from code_executor.constants import MAX_STDOUT_CHARS, SINGLE_THREAD_ENV
from code_executor.processes import harden_run_process, sandbox_environment
from code_executor.run_users import RunUser

READY = b"ready"
_START_TIMEOUT_SECONDS = 60
_FORK_TIMEOUT_SECONDS = 10


class Loader:
    """The server's side: starts the loader, and restarts it if it died."""

    def __init__(self, config: dict[str, Any]) -> None:
        self._config = config
        self._process: subprocess.Popen | None = None
        self._socket: socket.socket | None = None
        self._lock = threading.Lock()

    @property
    def pid(self) -> int | None:
        return self._process.pid if self._process else None

    def start(self) -> None:
        with self._lock:
            self._ensure_started()

    def fork(self, user: RunUser | None) -> tuple[Connection, int]:
        """Start a run. Returns its connection and pid.

        It gets its code when it has reported READY.
        """
        with self._lock:
            for attempt in (1, 2):
                try:
                    self._ensure_started()
                    return self._fork(user)
                except OSError:
                    # Nothing has run yet, so starting over is safe.
                    self._stop()
                    if attempt == 2:
                        raise
        raise AssertionError("unreachable")

    def stop(self) -> None:
        with self._lock:
            self._stop()

    def _ensure_started(self) -> None:
        if self._process is not None and self._process.poll() is None:
            return
        self._stop()
        ours, theirs = socket.socketpair()
        environment = sandbox_environment()
        environment.update(SINGLE_THREAD_ENV)
        home = str(Path(tempfile.gettempdir()) / "code-executor-loader")
        os.makedirs(home, mode=0o700, exist_ok=True)
        environment.update(HOME=home, TMPDIR=home, MPLCONFIGDIR=f"{home}/matplotlib")
        # Import the same code as this server.
        environment["PYTHONPATH"] = os.pathsep.join(path for path in sys.path if path)
        with theirs:
            self._process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "code_executor.loader",
                    str(theirs.fileno()),
                    json.dumps(self._config),
                ],
                env=environment,
                pass_fds=(theirs.fileno(),),
                stdin=subprocess.DEVNULL,
            )
        self._socket = ours
        ours.settimeout(_START_TIMEOUT_SECONDS)
        if _read_line(ours) != "ready":
            raise ConnectionError("The loader did not start")
        ours.settimeout(_FORK_TIMEOUT_SECONDS)

    def _fork(self, user: RunUser | None) -> tuple[Connection, int]:
        assert self._socket is not None
        parent, child = Pipe()
        try:
            identity = None if user is None else [user.uid, str(user.home)]
            message = json.dumps(identity).encode() + b"\n"
            socket.send_fds(self._socket, [message], [child.fileno()])
            answer = _read_line(self._socket)
            if not answer.isdigit():
                raise ConnectionError(f"The loader could not fork: {answer}")
            return parent, int(answer)
        except BaseException:
            parent.close()
            raise
        finally:
            child.close()

    def _stop(self) -> None:
        if self._socket is not None:
            self._socket.close()
            self._socket = None
        if self._process is not None:
            self._process.kill()
            self._process.wait()
            self._process = None


def _read_line(connection: socket.socket) -> str:
    data = b""
    while not data.endswith(b"\n"):
        chunk = connection.recv(4096)
        if not chunk:
            raise ConnectionError("The loader is gone")
        data += chunk
    return data.decode().strip()


def main(argv: list[str]) -> None:
    from code_executor.execution_environment import ExecutionEnvironment

    control = socket.socket(fileno=int(argv[0]))
    config = json.loads(argv[1])
    harden_run_process()
    environment = ExecutionEnvironment(
        config["artifacts_dir"], config["wotbot_url"], config["file_settings"]
    )
    # The kernel collects finished runs.
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    # Keep the garbage collector from copying the shared memory in every run.
    gc.collect()
    gc.freeze()
    control.sendall(b"ready\n")
    while True:
        message, descriptors, _, _ = socket.recv_fds(control, 4096, 1)
        if not message:
            return
        connection = Connection(descriptors[0])
        try:
            pid = os.fork()
        except OSError as exc:
            connection.close()
            control.sendall(f"! {exc.strerror}\n".encode())
            continue
        if pid == 0:
            control.close()
            _run(environment, connection, json.loads(message), config)
        connection.close()
        control.sendall(f"{pid}\n".encode())


def _run(
    environment: Any,
    connection: Connection,
    identity: list | None,
    config: dict[str, Any],
) -> None:
    """The run itself, in the forked child. Never returns."""
    try:
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        os.setsid()
        _limit(config, own_user=identity is not None)
        if identity is not None:
            _become(*identity)
        harden_run_process()
        # The fork copied the generator's state: runs would draw equal numbers.
        environment.np.random.seed()
        # Only now can the server find and stop this process by its user.
        connection.send_bytes(READY)
        request = json.loads(connection.recv_bytes())
        result = _execute(environment, request, config)
        connection.send_bytes(json.dumps(result, default=str, skipkeys=True).encode())
    except BaseException:  # noqa: BLE001 - executed code can raise anything
        traceback.print_exc()
    finally:
        os._exit(0)


def _execute(
    environment: Any, request: dict[str, Any], config: dict[str, Any]
) -> dict[str, Any]:
    from code_executor.run_data import RunData

    data = None
    if request["saved"] is not None:
        stage = environment.file_store.stage_dir(request["execution_id"])
        data = RunData(stage, request["saved"], config["saved_data_max_bytes"])
        environment.use_saved_data(data)
    try:
        result = environment.execute_code(
            request["code"], request["execution_id"], request["wot_token"]
        )
        if data is not None and result["ok"]:
            result["loaded"] = data.loaded
            try:
                result["saved"], result["not_saved"], result["replaced"] = data.save(
                    environment.user_variables()
                )
            except BaseException:  # noqa: BLE001 - objects define how they pickle
                # The run itself succeeded, and its device actions happened.
                traceback.print_exc()
        return result
    except BaseException as exc:  # noqa: BLE001 - reported to the caller
        error = "".join(traceback.format_exception_only(exc)).strip()
        return {
            "ok": False,
            "error": error[:MAX_STDOUT_CHARS],
            "stdout": "",
            "wot_calls": environment.wot_calls.copy(),
        }


def _limit(config: dict[str, Any], *, own_user: bool) -> None:
    if not sys.platform.startswith("linux"):
        return
    import resource

    def limit(kind: int, value: int) -> None:
        resource.setrlimit(kind, (value, value))

    limit(resource.RLIMIT_CORE, 0)
    limit(resource.RLIMIT_FSIZE, config["file_max_bytes"])
    # The limit counts what the libraries already use, which all runs share.
    limit(resource.RLIMIT_DATA, _data_size() + config["run_memory_bytes"])
    if own_user:
        # Counted per Unix user, so only with one user per run.
        limit(resource.RLIMIT_NPROC, config["run_max_processes"])
        # If the container still runs out of memory, a run ends, never the server.
        # Only root may set this, as the process is not dumpable.
        Path("/proc/self/oom_score_adj").write_text("900")


def _data_size() -> int:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmData:"):
            return int(line.split()[1]) * 1024
    raise RuntimeError("The kernel does not report the size of the data segment")


def _become(uid: int, home: str) -> None:
    os.umask(0o077)
    os.setgroups([])
    os.setgid(uid)
    os.setuid(uid)
    os.chdir(home)
    os.environ.update(HOME=home, TMPDIR=home, MPLCONFIGDIR=f"{home}/matplotlib")
    tempfile.tempdir = None


if __name__ == "__main__":
    # Run the imported module, not this __main__ copy of it.
    from code_executor.loader import main as _main  # noqa: PLW0406

    _main(sys.argv[1:])
