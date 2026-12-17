"""Watchdog / self-healing: detect stuck workers and stalled progress."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from pypostx.config import Settings
from pypostx.jobs import HealthState

logger = logging.getLogger("pypostx.watchdog")


@dataclass
class WatchdogSnapshot:
    health: HealthState
    last_activity_at: float
    last_article_at: float | None
    monitor_ok: bool
    pool_idle: int
    pool_total: int
    active_jobs: int
    # idle | prep | posting — article progress only applies while posting
    phase: str = "idle"
    notes: list[str] = field(default_factory=list)


class Watchdog:
    def __init__(
        self,
        settings: Settings,
        get_snapshot: Callable[[], WatchdogSnapshot],
        on_stuck: Callable[[WatchdogSnapshot], None] | None = None,
    ) -> None:
        self.settings = settings
        self.get_snapshot = get_snapshot
        self.on_stuck = on_stuck
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_snapshot: WatchdogSnapshot | None = None
        self._last_stuck_log_at = 0.0
        self._last_stuck_key: str | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="watchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _emit_stuck(self, snap: WatchdogSnapshot, key: str, note: str) -> None:
        snap.notes.append(note)
        now = time.monotonic()
        # Debounce identical STUCK spam (was every watchdog_interval during long PAR2).
        if key == self._last_stuck_key and now - self._last_stuck_log_at < 60.0:
            return
        self._last_stuck_key = key
        self._last_stuck_log_at = now
        logger.error("Watchdog: STUCK detected: %s", note)
        if self.on_stuck:
            self.on_stuck(snap)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                snap = self.get_snapshot()
                self.last_snapshot = snap
                now = time.monotonic()
                if snap.active_jobs > 0:
                    if snap.phase == "posting" and snap.last_article_at is not None:
                        idle = now - snap.last_article_at
                        if idle > self.settings.no_progress_sec:
                            self._emit_stuck(
                                snap,
                                "no_article_progress",
                                f"no article progress for {idle:.0f}s",
                            )
                    elif now - snap.last_activity_at > self.settings.worker_heartbeat_sec:
                        # Prep (RAR/PAR2) and posting without successes yet: activity only.
                        idle_act = now - snap.last_activity_at
                        self._emit_stuck(
                            snap,
                            f"no_activity:{snap.phase}",
                            f"no worker activity for {idle_act:.0f}s "
                            f"(phase={snap.phase}, heartbeat={self.settings.worker_heartbeat_sec:.0f}s)",
                        )
            except Exception:
                logger.exception("Watchdog error")
            self._stop.wait(self.settings.watchdog_interval_sec)
