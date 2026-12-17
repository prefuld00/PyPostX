"""Single-instance file lock (fcntl)."""

from __future__ import annotations

import fcntl
import os
from pathlib import Path
from typing import TextIO

from pypostx.utils import ensure_dir


class InstanceLockError(RuntimeError):
    pass


class InstanceLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._fh: TextIO | None = None

    def acquire(self) -> None:
        ensure_dir(self.path.parent)
        fh = open(self.path, "a+", encoding="utf-8")
        self._fh = fh
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            fh.close()
            self._fh = None
            raise InstanceLockError(
                f"Another PyPostX instance is already running (lock: {self.path})"
            ) from exc
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()))
        fh.flush()

    def release(self) -> None:
        if self._fh is not None:
            try:
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            finally:
                self._fh.close()
                self._fh = None

    def __enter__(self) -> InstanceLock:
        self.acquire()
        return self

    def __exit__(self, *args: object) -> None:
        self.release()
