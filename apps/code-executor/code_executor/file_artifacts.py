"""Bounded file publication, with private staging and original-byte retrieval.

The process supervising an execution owns publication. Workers only create
staged files, so killing or rolling back a worker cannot expose partial output.

Workers run code nobody reviewed, so nothing they stage or report is trusted:
publication moves a staged file into directories only the server can list, and
only then checks what it is. With ``ISOLATE_SESSIONS`` the server owns those
directories and each session has its own staging directory, so code reaches
neither published files nor what another session stages.

Each artifact belongs to an owner, the tenant it was made for. Its ID is random,
and a reader that names an owner gets only that owner's artifacts.
"""

from __future__ import annotations

import hashlib
import io
import json
import mimetypes
import os
import re
import shutil
import stat
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from code_executor.models.settings import Settings
from code_executor.session_users import SessionUser, remove

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}\Z")
_PREVIEW_ID = re.compile(r"[0-9a-f-]{36}\.(?:png|json)\Z")
_MAX_MANIFEST_BYTES = 64 * 1024
# Artifacts stored without an owner, as before tenants existed. They belong to
# WoTBot's default tenant, like all other data from that time.
DEFAULT_OWNER = "default"


def valid_id(value: str) -> bool:
    return bool(_ID.fullmatch(value)) and ".." not in value


def safe_filename(value: str) -> str:
    name = value.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if ord(c) >= 32 and ord(c) != 127)[:200]
    return name if name not in {"", ".", ".."} else "download"


class FileArtifacts:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.root = Path(settings.artifacts_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        for name in (".staging", ".files", ".manifests", ".owners"):
            path = self.root / name
            if path.is_symlink():
                raise ValueError("Artifact storage directories cannot be symlinks")
            path.mkdir(exist_ok=True)

    def make_private(self) -> None:
        """Let session users only pass through to their own staging directory."""
        for name in (".files", ".manifests", ".owners"):
            (self.root / name).chmod(0o700)
        for path in (self.root, self.root / ".staging"):
            path.chmod(0o711)
        # Files from before sessions had their own users are world-readable,
        # and executions cut off by a restart left theirs staged.
        for path in self.root.iterdir():
            if path.is_file() and not path.is_symlink():
                path.chmod(0o600)
        for path in (self.root / ".staging").iterdir():
            remove(path)

    def prepare_stage(self, execution_id: str, user: SessionUser | None = None) -> None:
        """Create an execution's staging directory, for its session user only."""
        stage = self.stage_dir(execution_id)
        stage.mkdir(mode=0o700)
        if user is not None:
            os.chown(stage, user.uid, user.uid)

    def stage_dir(self, execution_id: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{32}", execution_id):
            raise ValueError("Invalid execution id")
        path = self.root / ".staging" / execution_id
        if path.is_symlink():
            raise ValueError("Invalid staging directory")
        return path

    def save(
        self,
        execution_id: str,
        data: Any,
        *,
        filename: str,
        mime_type: str | None = None,
        source: dict | None = None,
    ) -> dict[str, Any]:
        if not isinstance(filename, str):
            raise TypeError("filename must be a string")
        filename = safe_filename(filename)
        mime = (
            mime_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
        )
        if (
            not isinstance(mime, str)
            or len(mime) > 200
            or not re.fullmatch(r"[\x20-\x7e]+", mime)
        ):
            raise ValueError("Invalid MIME type")
        if isinstance(data, str):
            data = io.BytesIO(data.encode("utf-8"))
        elif isinstance(data, bytes):
            data = io.BytesIO(data)
        elif not callable(getattr(data, "read", None)):
            raise TypeError(
                "save_artifact expects bytes, text, or an opened binary stream"
            )
        stage = self.stage_dir(execution_id)
        stage.mkdir(exist_ok=True)
        # Charts and images are staged here too, and have no such limits.
        existing = [p for p in stage.iterdir() if p.name.startswith("file-")]
        if len(existing) >= self.settings.artifact_max_files_per_execution:
            raise ValueError("Artifact count limit exceeded")
        remaining = self.settings.artifact_max_execution_bytes - sum(
            p.stat().st_size for p in existing
        )
        limit = min(self.settings.artifact_max_bytes, remaining)
        suffix = Path(filename).suffix.lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,12}", suffix):
            suffix = ""
        artifact_id = "file-" + uuid4().hex + suffix
        path = stage / artifact_id
        digest, size = hashlib.sha256(), 0
        try:
            with path.open("xb") as output:
                while True:
                    chunk = data.read(min(65536, max(1, limit - size + 1)))
                    if not isinstance(chunk, bytes):
                        raise TypeError("Artifact streams must return bytes")
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > limit:
                        raise ValueError("Artifact byte limit exceeded")
                    digest.update(chunk)
                    output.write(chunk)
            descriptor = {
                "id": artifact_id,
                "kind": "file",
                "filename": filename,
                "mime_type": mime,
                "size_bytes": size,
                "sha256": digest.hexdigest(),
                "uri": f"wotbot://artifacts/{artifact_id}",
                "content_uri": f"wotbot://artifacts/{artifact_id}/content",
                "source": source or {"representation": "derived"},
            }
            (stage / f".manifest-{artifact_id}").write_text(
                json.dumps({"version": 1, **descriptor}), encoding="utf-8"
            )
            return descriptor
        except BaseException:
            path.unlink(missing_ok=True)
            (stage / f".manifest-{artifact_id}").unlink(missing_ok=True)
            raise

    def publish(
        self, execution_id: str, files: list[dict], *, owner: str | None = None
    ) -> list[dict]:
        stage = self.stage_dir(execution_id)
        published: list[str] = []
        try:
            for item in files:
                artifact_id = item["id"]
                if not isinstance(artifact_id, str) or not valid_id(artifact_id):
                    raise ValueError("Invalid artifact id")
                self._require_unused(artifact_id)
                manifest = self.root / ".manifests" / artifact_id
                # Retention begins when the result becomes available, even if
                # the program created this file early in a long execution.
                self._adopt(stage / artifact_id, self.root / ".files" / artifact_id)
                published.append(artifact_id)
                self._adopt(stage / f".manifest-{artifact_id}", manifest)
                _check_manifest(manifest, artifact_id)
                self._set_owner(artifact_id, owner)
            return [self.describe(artifact_id) for artifact_id in published]
        except BaseException:
            for artifact_id in published:
                self._delete(artifact_id)
            raise

    def publish_previews(
        self, execution_id: str, names: list[str], *, owner: str | None = None
    ) -> list[str]:
        """Publish the charts and images an execution staged."""
        stage = self.stage_dir(execution_id)
        published: list[str] = []
        try:
            for name in names:
                if not isinstance(name, str) or not _PREVIEW_ID.fullmatch(name):
                    raise ValueError("Invalid artifact id")
                self._require_unused(name)
                self._adopt(stage / name, self.root / name)
                published.append(name)
                self._set_owner(name, owner)
            return published
        except BaseException:
            for name in published:
                self._delete(name)
            raise

    def store(self, name: str, content: bytes, *, owner: str | None = None) -> None:
        """Store bytes the server itself was given, such as generated HTML."""
        if not valid_id(name):
            raise ValueError("Invalid artifact id")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with os.fdopen(os.open(self.root / name, flags, 0o600), "wb") as output:
            output.write(content)
        self._set_owner(name, owner)

    def _require_unused(self, artifact_id: str) -> None:
        # A worker names what it publishes; it must not replace anything.
        for path in (self.root / ".files" / artifact_id, self.root / artifact_id):
            if os.path.lexists(path):
                raise ValueError("Artifact already exists")

    @staticmethod
    def _adopt(staged: Path, target: Path) -> None:
        """Take over a staged file, which its worker may still be changing.

        It is checked where the worker can no longer swap it, so a link or
        another kind of file cannot take its place in between.
        """
        os.replace(staged, target)
        try:
            info = target.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Artifacts must be regular files, not symlinks")
            if info.st_uid != os.geteuid():
                os.chown(target, os.geteuid(), os.getegid())
            target.chmod(0o600)
            os.utime(target, None)
        except BaseException:
            remove(target)
            raise

    def _set_owner(self, artifact_id: str, owner: str | None) -> None:
        if owner:
            path = self.root / ".owners" / artifact_id
            path.write_text(owner, encoding="utf-8")

    def owner(self, artifact_id: str) -> str:
        if not valid_id(artifact_id):
            raise ValueError("Invalid artifact id")
        try:
            return (self.root / ".owners" / artifact_id).read_text(encoding="utf-8")
        except FileNotFoundError:
            return DEFAULT_OWNER

    def _delete(self, artifact_id: str) -> None:
        for path in (
            self.root / ".files" / artifact_id,
            self.root / ".manifests" / artifact_id,
            self.root / ".owners" / artifact_id,
            self.root / artifact_id,
        ):
            path.unlink(missing_ok=True)

    def discard(self, execution_id: str) -> None:
        shutil.rmtree(self.stage_dir(execution_id), ignore_errors=True)

    def path(self, artifact_id: str) -> Path:
        if not valid_id(artifact_id):
            raise ValueError("Invalid artifact id")
        manifest = self.root / ".manifests" / artifact_id
        if manifest.is_symlink():
            raise ValueError("Invalid artifact manifest")
        path = (
            self.root / ".files" / artifact_id
            if manifest.is_file()
            else self.root / artifact_id
        )
        if path.is_symlink() or not path.is_file():
            raise FileNotFoundError("Artifact not found")
        if manifest.is_file() and time.time() >= (
            path.stat().st_mtime + self.settings.file_artifacts_ttl_seconds
        ):
            raise FileNotFoundError("Artifact expired")
        return path

    def describe(self, artifact_id: str) -> dict[str, Any]:
        path = self.path(artifact_id)
        manifest = self.root / ".manifests" / artifact_id
        if manifest.is_file():
            descriptor = json.loads(manifest.read_text(encoding="utf-8"))
            descriptor.pop("version", None)
        else:
            # Legacy charts, images and uploads remain readable without migration.
            with path.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            descriptor = {
                "id": artifact_id,
                "filename": artifact_id,
                "kind": "plotly"
                if path.suffix == ".json"
                else (
                    "image"
                    if path.suffix in {".png", ".jpg", ".jpeg", ".gif", ".webp"}
                    else "file"
                ),
                "mime_type": mimetypes.guess_type(artifact_id)[0]
                or "application/octet-stream",
                "size_bytes": path.stat().st_size,
                "sha256": digest,
                "uri": f"wotbot://artifacts/{artifact_id}",
                "content_uri": f"wotbot://artifacts/{artifact_id}/content",
            }
        modified = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        ttl = (
            self.settings.file_artifacts_ttl_seconds
            if manifest.is_file()
            else self.settings.artifacts_ttl_seconds
        )
        return {
            **descriptor,
            "retention": "ephemeral",
            "ttl_seconds": ttl,
            "modified_at": modified.isoformat(),
            "expires_at": (modified + timedelta(seconds=ttl)).isoformat(),
        }

    def cleanup(self) -> None:
        cutoff = time.time() - self.settings.file_artifacts_ttl_seconds
        for path in (self.root / ".files").iterdir():
            if (
                not path.is_symlink()
                and path.is_file()
                and path.stat().st_mtime <= cutoff
            ):
                path.unlink(missing_ok=True)
                (self.root / ".manifests" / path.name).unlink(missing_ok=True)
        for path in (self.root / ".manifests").iterdir():
            if not (self.root / ".files" / path.name).is_file():
                path.unlink(missing_ok=True)
        for path in (self.root / ".owners").iterdir():
            if not (
                (self.root / ".files" / path.name).is_file()
                or (self.root / path.name).is_file()
            ):
                path.unlink(missing_ok=True)
        # Allow a live execution to exceed a short configured artifact TTL.
        deadline = time.time() - max(
            self.settings.artifacts_ttl_seconds,
            self.settings.execution_timeout_seconds + 60,
        )
        for path in (self.root / ".staging").iterdir():
            if (
                path.is_dir()
                and not path.is_symlink()
                and path.stat().st_mtime < deadline
            ):
                shutil.rmtree(path, ignore_errors=True)


def _check_manifest(path: Path, artifact_id: str) -> None:
    if path.stat().st_size > _MAX_MANIFEST_BYTES:
        raise ValueError("Artifact manifest is too large")
    descriptor = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(descriptor, dict) or descriptor.get("id") != artifact_id:
        raise ValueError("Artifact manifest does not match its file")
