"""Data a chat keeps between runs: its tables, lists and dicts.

Every run is a new process, so its variables end with it. What a successful run
leaves in plain data variables is saved in the chat's folder, and later runs
read it back with ``load("name")``.

The files are pickles. Opening one can execute code, so only a run opens them,
as its own Unix user; this server moves and deletes them, and never reads them.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from code_executor.file_artifacts import DEFAULT_OWNER, FileArtifacts
from code_executor.models.settings import Settings
from code_executor.run_users import RunUser

# Below an execution's staging directory: what it may read.
LENT_DIR = "saved"
MAX_ENTRIES = 24

_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,47}\Z", re.ASCII)
_TYPE = re.compile(r"[A-Za-z]{1,20}[\[(][0-9, ]{0,40}[\])]\Z", re.ASCII)


def valid_name(name: Any) -> bool:
    return isinstance(name, str) and _NAME.fullmatch(name) is not None


def kept_dir(stage: Path) -> Path:
    """Where an execution leaves data.

    Next to its staging directory, not inside: what is inside belongs to its
    user, who could put a link to a directory of someone else in this place.
    """
    return stage.with_name(f"{stage.name}.kept")


class SavedData:
    """The chats' folders. Callers run one execution per chat at a time."""

    def __init__(self, settings: Settings) -> None:
        self._max_bytes = settings.saved_data_max_bytes
        self._ttl = settings.saved_data_ttl_seconds
        self._root = Path(settings.artifacts_dir).resolve() / ".data"
        if self._root.is_symlink():
            raise ValueError("The saved data directory cannot be a symlink")
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._root.chmod(0o700)

    def lend(
        self,
        session_id: str,
        owner: str | None,
        stage: Path,
        user: RunUser | None = None,
    ) -> list[str]:
        """Let an execution read what its chat saved. Returns the names."""
        kept_dir(stage).mkdir(mode=0o700)
        if user is not None:
            os.chown(kept_dir(stage), user.uid, user.uid)
        folder = self._folder(session_id, owner)
        entries = self._entries(folder)
        lent = stage / LENT_DIR
        lent.mkdir(mode=0o755)
        lent.chmod(0o755)
        for name, entry in entries.items():
            # A link to a file that belongs to the server and is read-only.
            os.link(folder / entry["file"], lent / f"{name}.pkl")
        return list(entries)

    def keep(
        self,
        session_id: str,
        owner: str | None,
        stage: Path,
        saved: Any,
        loaded: Any,
        replaced: Any,
        started_at: float,
    ) -> None:
        """Take over what a successful execution left, all of it or nothing.

        ``replaced`` names data that has a new value which cannot be saved. The
        old one is out of date, so it goes.
        What it reports is not trusted: executed code can write it.
        """
        folder = self._folder(session_id, owner)
        entries = self._entries(folder)
        # A result calculated from saved data is no newer than that data.
        origins = [
            entries[name]["data_from"]
            for name in (loaded if isinstance(loaded, list) else [])
            if isinstance(name, str) and name in entries
        ]
        data_from = min([started_at, *origins])
        outdated = replaced if isinstance(replaced, list) else []
        kept: dict[str, dict[str, Any]] = {}
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            for name, kind in list((saved if isinstance(saved, dict) else {}).items())[
                :MAX_ENTRIES
            ]:
                if not valid_name(name) or not isinstance(kind, str):
                    raise ValueError("Invalid saved data")
                if not _TYPE.fullmatch(kind):
                    raise ValueError("Invalid saved data")
                file = f"{uuid4().hex}.pkl"
                FileArtifacts.adopt(kept_dir(stage) / f"{name}.pkl", folder / file)
                (folder / file).chmod(0o444)
                kept[name] = {
                    "file": file,
                    "type": kind,
                    "size": (folder / file).stat().st_size,
                    "saved_at": time.time(),
                    "data_from": data_from,
                }
            older = sorted(
                (
                    (name, entry)
                    for name, entry in entries.items()
                    if name not in kept and name not in outdated
                ),
                key=lambda item: item[1]["saved_at"],
                reverse=True,
            )
            # New data first, then as much of the older data as fits.
            result: dict[str, dict[str, Any]] = {}
            size = 0
            for name, entry in [*kept.items(), *older]:
                if (
                    len(result) < MAX_ENTRIES
                    and size + entry["size"] <= self._max_bytes
                ):
                    result[name] = entry
                    size += entry["size"]
            self._write(folder, result)
        finally:
            self._remove_unlisted(folder)

    def describe(
        self, session_id: str, owner: str | None
    ) -> tuple[dict[str, dict[str, Any]], float | None]:
        """What the chat has saved, and until when. This counts as using it."""
        folder = self._folder(session_id, owner)
        entries = self._entries(folder)
        if not entries:
            return {}, None
        os.utime(folder / "index.json")
        return {
            name: {key: entry[key] for key in ("type", "saved_at", "data_from")}
            for name, entry in entries.items()
        }, time.time() + self._ttl

    def delete(self, session_id: str) -> None:
        shutil.rmtree(self._session_folder(session_id), ignore_errors=True)

    def cleanup(self, in_use: set[str]) -> None:
        """Delete folders not used for their retention time."""
        busy = {self._session_folder(session_id) for session_id in in_use}
        for session_folder in self._root.iterdir():
            if session_folder in busy:
                continue
            for folder in session_folder.iterdir():
                if not self._entries(folder):
                    shutil.rmtree(folder, ignore_errors=True)
            if not any(session_folder.iterdir()):
                session_folder.rmdir()

    def _session_folder(self, session_id: str) -> Path:
        return self._root / hashlib.sha256(session_id.encode()).hexdigest()

    def _folder(self, session_id: str, owner: str | None) -> Path:
        # Another tenant that names the same session gets a folder of its own.
        name = hashlib.sha256((owner or DEFAULT_OWNER).encode()).hexdigest()
        return self._session_folder(session_id) / name

    def _entries(self, folder: Path) -> dict[str, dict[str, Any]]:
        index = folder / "index.json"
        try:
            if index.stat().st_mtime + self._ttl <= time.time():
                return {}
            entries = json.loads(index.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}
        return {n: e for n, e in entries.items() if (folder / e["file"]).is_file()}

    @staticmethod
    def _write(folder: Path, entries: dict[str, dict[str, Any]]) -> None:
        # Replacing the index is what makes new data count, in one step.
        draft = folder / "index.new"
        draft.write_text(json.dumps(entries), encoding="utf-8")
        os.replace(draft, folder / "index.json")

    def _remove_unlisted(self, folder: Path) -> None:
        listed = {entry["file"] for entry in self._entries(folder).values()}
        for path in folder.glob("*.pkl"):
            if path.name not in listed:
                path.unlink(missing_ok=True)
