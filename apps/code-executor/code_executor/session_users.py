"""Unix users that keep the code of different sessions apart.

Executed code can do whatever its Unix user can. If every session ran as the
same user, code of one tenant could list, change and delete the files another
tenant exports, and signal its processes. With ``ISOLATE_SESSIONS`` the server
runs as root with a few capabilities, and gives each session a user of its own:
the server owns everything published, and a session reaches only its own files.
"""

from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

# Away from the image's accounts, and within the 65536 IDs a user namespace
# usually maps. IDs are handed out in order, so one is only used again after
# 40000 sessions; until then, nothing an ended session left can be reached.
FIRST_UID = 20000
LAST_UID = 59999

# World-writable places in the container where code may leave files.
_SHARED_DIRS = (Path("/tmp"), Path("/dev/shm"))
_KILL_TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True)
class SessionUser:
    uid: int
    home: Path


def can_isolate() -> bool:
    """Whether this process may start processes as other users."""
    return os.name == "posix" and os.geteuid() == 0


class SessionUsers:
    """Hands out one Unix user per session and cleans up after it."""

    def __init__(self, base: Path | None = None) -> None:
        self._base = base or Path(tempfile.gettempdir()) / "code-executor-sessions"
        self._next = FIRST_UID
        self._active: set[int] = set()
        # Sessions may pass through, but not see which others exist.
        self._base.mkdir(mode=0o711, exist_ok=True)
        self._base.chmod(0o711)

    def acquire(self) -> SessionUser:
        uid = self._next_uid()
        home = self._base / str(uid)
        if home.is_symlink() or home.exists():
            remove(home)
        home.mkdir(mode=0o700)
        os.chown(home, uid, uid)
        self._active.add(uid)
        return SessionUser(uid=uid, home=home)

    def verify(self) -> None:
        """Fail now, not at the first execution, if a capability is missing."""
        user = self.acquire()
        process = subprocess.Popen(
            ["sleep", "60"],
            user=user.uid,
            group=user.uid,
            extra_groups=[],
            cwd=user.home,
        )
        try:
            os.kill(process.pid, signal.SIGKILL)
        finally:
            process.wait()
        self.release(user)

    def _next_uid(self) -> int:
        for _ in range(LAST_UID - FIRST_UID + 1):
            uid = self._next
            self._next = FIRST_UID if uid == LAST_UID else uid + 1
            if uid not in self._active:
                return uid
        raise RuntimeError("No Unix user is left for another session")

    def release(self, user: SessionUser) -> None:
        """Stop everything the session started and remove what it left."""
        if not kill_processes(user.uid):
            # The ID stays taken, so no later session can meet what is left.
            logger.error("Processes of session user %s did not stop", user.uid)
            return
        remove(user.home)
        for directory in _SHARED_DIRS:
            _remove_owned(directory, user.uid)
        self._active.discard(user.uid)


def processes_of(uid: int) -> list[int]:
    """The live processes running as ``uid``.

    Read from ``status``: the owner of ``/proc/<pid>`` is root for processes
    that are not dumpable, as workers are.
    """
    found = []
    for entry in os.listdir("/proc"):
        if entry.isdigit() and process_uid(int(entry)) == uid:
            found.append(int(entry))
    return found


def process_uid(pid: int) -> int | None:
    """The user a live process runs as; None if it is gone or a zombie."""
    try:
        status = Path(f"/proc/{pid}/status").read_text(encoding="utf-8")
    except OSError:
        return None
    fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
    if fields.get("State", "").split()[:1] == ["Z"]:
        return None
    return int(fields["Uid"].split()[0])


def kill_processes(uid: int) -> bool:
    """Kill every process of ``uid``; whether none is left."""
    deadline = time.monotonic() + _KILL_TIMEOUT_SECONDS
    while True:
        pids = processes_of(uid)
        if not pids:
            return True
        if time.monotonic() > deadline:
            return False
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        time.sleep(0.01)


def remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


def _remove_owned(directory: Path, uid: int) -> None:
    try:
        entries = list(directory.iterdir())
    except OSError:
        return
    for path in entries:
        try:
            if path.lstat().st_uid == uid:
                remove(path)
        except OSError:
            continue
