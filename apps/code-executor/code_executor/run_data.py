"""The chat's saved data as a run sees it: ``load(name)``, and what it leaves."""

from __future__ import annotations

import hashlib
import pickle
from pathlib import Path
from typing import Any

from code_executor.saved_data import LENT_DIR, kept_dir, valid_name

MAX_SAVED_PER_RUN = 12


class _TooLargeError(Exception):
    pass


class _LimitedFile:
    """Writes a file up to a size, and knows the digest of what it wrote."""

    def __init__(self, file: Any, limit: int) -> None:
        self._file = file
        self._limit = limit
        self.size = 0
        self.digest = hashlib.sha256()

    def write(self, data: Any) -> int:
        size = memoryview(data).nbytes
        self.size += size
        if self.size > self._limit:
            raise _TooLargeError
        self.digest.update(data)
        self._file.write(data)
        return size


class _Digest:
    def __init__(self) -> None:
        self.digest = hashlib.sha256()

    def write(self, data: Any) -> int:
        self.digest.update(data)
        return memoryview(data).nbytes


class RunData:
    def __init__(self, stage: Path, names: list[str], max_bytes: int) -> None:
        self._lent = stage / LENT_DIR
        self._kept = kept_dir(stage)
        self._max_bytes = max_bytes
        self.names = names
        self.loaded: list[str] = []

    def load(self, name: str) -> Any:
        """Return data an earlier run of this conversation saved."""
        if name not in self.names:
            available = ", ".join(self.names) or "nothing"
            raise LookupError(
                f"No saved data named {name!r} (saved: {available}). "
                "It may have expired: get it from its source again."
            )
        value = self._read(name)
        if name not in self.loaded:
            self.loaded.append(name)
        return value

    def _read(self, name: str) -> Any:
        with (self._lent / f"{name}.pkl").open("rb") as file:
            return pickle.load(file)

    def save(
        self, variables: dict[str, Any]
    ) -> tuple[dict[str, str], list[str], list[str]]:
        """Save plain data, the latest first.

        Returns what is saved, what was left out, and the names of earlier data
        that has a new value now, but none that is saved.
        """
        saved: dict[str, str] = {}
        left_out: list[str] = []
        replaced = {name for name in self.names if name in variables}
        remaining = self._max_bytes
        for name, value in reversed(variables.items()):
            if not valid_name(name) or (kind := describe(value)) is None:
                continue
            if len(saved) == MAX_SAVED_PER_RUN:
                left_out.append(name)
                continue
            path = self._kept / f"{name}.pkl"
            try:
                with path.open("wb") as file:
                    output = _LimitedFile(file, remaining)
                    pickle.dump(value, output, protocol=5)
                if name in self.loaded and self._unchanged(name, output):
                    # Keeps its age: loading data does not make it newer.
                    path.unlink()
                    replaced.discard(name)
                    continue
            except Exception:  # noqa: BLE001 - objects define how they pickle
                # Data too large, or holding something that cannot be saved.
                path.unlink(missing_ok=True)
                left_out.append(name)
                continue
            remaining -= output.size
            saved[name] = kind
            replaced.discard(name)
        return saved, left_out[:MAX_SAVED_PER_RUN], sorted(replaced)

    def _unchanged(self, name: str, output: _LimitedFile) -> bool:
        original = _Digest()
        pickle.dump(self._read(name), original, protocol=5)
        return original.digest.digest() == output.digest.digest()


def describe(value: Any) -> str | None:
    """The kind and size of plain data; None for anything else."""
    import numpy as np
    import pandas as pd

    kind = type(value)
    # By identity: comparing could call code of a user-defined type.
    if kind is dict or kind is list or kind is tuple:
        return f"{kind.__name__}[{len(value)}]" if value else None
    if kind is pd.DataFrame or kind is pd.Series or kind is np.ndarray:
        return f"{kind.__name__}{value.shape}"
    return None
