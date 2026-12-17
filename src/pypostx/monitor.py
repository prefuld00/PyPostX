"""Directory monitor with stability detection for files and folders."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from pypostx.config import Settings
from pypostx.utils import ensure_dir

logger = logging.getLogger("pypostx.monitor")


@dataclass(frozen=True)
class StableSource:
    """A top-level file or folder under the monitor directory ready to upload."""

    path: Path
    size: int
    mtime: float
    is_dir: bool = False


# Backward-compatible alias used by older tests / call sites.
StableFile = StableSource


@dataclass
class _Pending:
    fingerprint: object
    size: int
    mtime: float
    stable_count: int
    first_seen: float
    is_dir: bool


def source_tree_stats(root: Path) -> tuple[int, float, tuple[tuple[str, int, float], ...]]:
    """Return (total_bytes, newest_mtime, sorted file fingerprint) for a folder tree.

    Symlinks are ignored. Empty directories contribute nothing until they contain files.
    """
    files: list[tuple[str, int, float]] = []
    total = 0
    newest = 0.0
    if not root.is_dir() or root.is_symlink():
        return 0, 0.0, ()
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            continue
        name = path.name
        if name.startswith("."):
            continue
        if not path.is_file():
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        rel = str(path.relative_to(root))
        files.append((rel, st.st_size, st.st_mtime))
        total += st.st_size
        newest = max(newest, st.st_mtime)
    return total, newest, tuple(files)


def file_fingerprint(path: Path) -> tuple[int, float]:
    st = path.stat()
    return st.st_size, st.st_mtime


class DirectoryMonitor:
    def __init__(
        self,
        settings: Settings,
        on_stable: Callable[[StableSource], None] | None = None,
    ) -> None:
        self.settings = settings
        self.on_stable = on_stable
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pending: dict[Path, _Pending] = {}
        self._emitted: set[Path] = set()
        self.last_scan_at: float = 0.0

    def start(self) -> None:
        ensure_dir(self.settings.monitor_dir)
        self._thread = threading.Thread(target=self._loop, name="monitor", daemon=True)
        self._thread.start()
        logger.info("Monitoring %s (files and folders)", self.settings.monitor_dir)

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.scan_once()
            except Exception:
                logger.exception("Monitor scan error")
            self._stop.wait(self._scan_delay())

    def _scan_delay(self) -> float:
        """Pending sources use stability_interval_sec; idle scans use monitor_sec_delay_scan."""
        if self._pending:
            return self.settings.stability_interval_sec
        return self.settings.monitor_sec_delay_scan

    def scan_once(self) -> list[StableSource]:
        self.last_scan_at = time.monotonic()
        ready: list[StableSource] = []
        folder = self.settings.monitor_dir
        if not folder.is_dir():
            ensure_dir(folder)
            return ready
        seen: set[Path] = set()
        for entry in folder.iterdir():
            if entry.name.startswith("."):
                continue
            if entry.is_symlink():
                continue
            if entry.is_file():
                item = self._consider_file(entry)
            elif entry.is_dir():
                item = self._consider_dir(entry)
            else:
                continue
            if item is None:
                continue
            seen.add(entry)
            if item is True:
                # Still pending / not yet stable.
                continue
            if not isinstance(item, StableSource):
                continue
            ready.append(item)
            self._emitted.add(entry)
            kind = "folder" if item.is_dir else "file"
            logger.info(
                "Stable %s ready: %s (%s bytes)",
                kind,
                entry.name,
                item.size,
            )
            if self.on_stable:
                try:
                    self.on_stable(item)
                except Exception:
                    logger.exception("on_stable callback failed for %s", entry)
        for stale in list(self._pending):
            if stale not in seen:
                self._pending.pop(stale, None)
                self._emitted.discard(stale)
        return ready

    def _consider_file(self, entry: Path) -> StableSource | bool | None:
        try:
            fp = file_fingerprint(entry)
        except OSError:
            return None
        size, mtime = fp
        prev = self._pending.get(entry)
        if prev is None:
            logger.info("NEW incoming file %s", entry.name)
        if prev is None or prev.fingerprint != fp or prev.is_dir:
            self._pending[entry] = _Pending(
                fingerprint=fp,
                size=size,
                mtime=mtime,
                stable_count=1,
                first_seen=time.monotonic(),
                is_dir=False,
            )
            return True
        prev.stable_count += 1
        if prev.stable_count >= self.settings.stability_checks and entry not in self._emitted:
            return StableSource(path=entry, size=size, mtime=mtime, is_dir=False)
        return True

    def _consider_dir(self, entry: Path) -> StableSource | bool | None:
        total, newest, files = source_tree_stats(entry)
        if not files:
            # Still being filled or empty — wait, do not emit.
            if entry not in self._pending:
                logger.info("NEW incoming folder %s (waiting for files)", entry.name)
                self._pending[entry] = _Pending(
                    fingerprint=(),
                    size=0,
                    mtime=0.0,
                    stable_count=0,
                    first_seen=time.monotonic(),
                    is_dir=True,
                )
            else:
                self._pending[entry].fingerprint = ()
                self._pending[entry].stable_count = 0
            return True
        fp = files
        prev = self._pending.get(entry)
        if prev is None:
            logger.info(
                "NEW incoming folder %s (%s file(s), %s bytes)",
                entry.name,
                len(files),
                total,
            )
        if prev is None or prev.fingerprint != fp or not prev.is_dir:
            self._pending[entry] = _Pending(
                fingerprint=fp,
                size=total,
                mtime=newest,
                stable_count=1,
                first_seen=time.monotonic(),
                is_dir=True,
            )
            return True
        prev.stable_count += 1
        prev.size = total
        prev.mtime = newest
        if prev.stable_count >= self.settings.stability_checks and entry not in self._emitted:
            return StableSource(path=entry, size=total, mtime=newest, is_dir=True)
        return True

    def forget(self, path: Path) -> None:
        self._pending.pop(path, None)
        self._emitted.discard(path)
