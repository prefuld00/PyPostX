"""Terminal progress bars with accurate live ETAs for RAR and PAR2.

ETA is derived from recent percent and/or byte-growth samples (not a fake
countdown). During PAR2 ``Writing recovery`` the remaining time comes from how
fast ``.par2`` volumes grow toward the expected recovery size.
"""

from __future__ import annotations

import logging
import re
import sys
import threading
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import BinaryIO, Callable, TextIO

logger = logging.getLogger("pypostx.progress")

_ACTIVE_LOCK = threading.Lock()
_ACTIVE: ProgressReporter | None = None
_BAR_WIDTH = 120
_SAMPLE_WINDOW_SEC = 20.0


def _active_reporter() -> ProgressReporter | None:
    with _ACTIVE_LOCK:
        return _ACTIVE


def pause_bar_for_log(stream: TextIO) -> None:
    """Clear the live bar line so a log record can print on its own row."""
    reporter = _active_reporter()
    if reporter is None or not reporter.live:
        return
    try:
        stream.write("\r" + " " * _BAR_WIDTH + "\r")
        stream.flush()
    except OSError:
        pass


def resume_bar_after_log() -> None:
    reporter = _active_reporter()
    if reporter is not None:
        reporter.redraw()


_PAR2_PCT = re.compile(
    r"(?P<phase>Constructing|Processing):\s*(?:(?P<pct>\d+(?:\.\d+)?)%|(?P<done>done\.?))",
    re.IGNORECASE,
)
_PAR2_PHASE = re.compile(
    r"(Opening:|Computing Reed Solomon|Writing recovery|Writing verification|Done)",
    re.IGNORECASE,
)
_RAR_PCT = re.compile(r"(?:^|\s)(\d{1,3})\s*%")


@dataclass(frozen=True)
class ProgressState:
    title: str
    phase: str
    percent: float
    elapsed_sec: float
    eta_sec: float | None

    def format_line(self, *, width: int = 28) -> str:
        bar = render_bar(self.percent, width=width)
        eta = f"ETA {format_duration(self.eta_sec)}" if self.eta_sec is not None else "ETA --"
        phase = f"  {self.phase}" if self.phase else ""
        return (
            f"{self.title} [{bar}] {self.percent:5.1f}%  "
            f"elapsed {format_duration(self.elapsed_sec)}  {eta}{phase}"
        )


def render_bar(percent: float, *, width: int = 28) -> str:
    pct = max(0.0, min(100.0, percent))
    filled = int(round(width * pct / 100.0))
    filled = max(0, min(width, filled))
    return "█" * filled + "░" * (width - filled)


def format_duration(seconds: float | None) -> str:
    if seconds is None:
        return "--"
    sec = max(0, int(round(seconds)))
    hours, rem = divmod(sec, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def par2_overall_percent(phase: str, phase_pct: float) -> float:
    """Map par2cmdline phases onto a 0–100% timeline.

    With high ``PAR2_PCT`` (e.g. 100) writing recovery is roughly half the work,
    so Processing only fills 5–50%%; byte growth fills 50–98%% during write.
    """
    name = phase.strip().lower()
    pct = max(0.0, min(100.0, phase_pct))
    if name.startswith("open"):
        return 1.0
    if "reed" in name or name.startswith("comput"):
        return 2.0
    if name.startswith("construct"):
        return 2.0 + 3.0 * (pct / 100.0)  # 2–5%
    if name.startswith("process"):
        return 5.0 + 45.0 * (pct / 100.0)  # 5–50%
    if "verif" in name:
        return 98.5
    if name.startswith("writ"):
        return 50.0
    if name.startswith("done"):
        return 100.0
    return pct


def parse_par2_progress(text: str) -> tuple[str, float] | None:
    match = _PAR2_PCT.search(text)
    if match:
        phase = match.group("phase")
        if match.group("done"):
            return phase, 100.0
        return phase, float(match.group("pct"))
    phase_match = _PAR2_PHASE.search(text)
    if not phase_match:
        return None
    raw = phase_match.group(1)
    if raw.lower().startswith("opening"):
        return "Opening", 0.0
    if "reed" in raw.lower():
        return "Computing matrix", 0.0
    if "writing recovery" in raw.lower():
        return "Writing recovery", 0.0
    if "writing verification" in raw.lower():
        return "Writing verification", 0.0
    if raw.lower().startswith("done"):
        return "Done", 100.0
    return None


def iter_progress_tokens(stream: BinaryIO) -> Iterator[str]:
    """Yield stdout pieces split on CR/LF so `\r` progress updates are visible live."""
    buf = b""
    while True:
        chunk = stream.read(256)
        if not chunk:
            if buf:
                yield buf.decode("utf-8", "replace")
            return
        buf += chunk
        while True:
            idx_r = buf.find(b"\r")
            idx_n = buf.find(b"\n")
            if idx_r < 0 and idx_n < 0:
                break
            if idx_r < 0:
                idx = idx_n
            elif idx_n < 0:
                idx = idx_r
            else:
                idx = min(idx_r, idx_n)
            piece, buf = buf[:idx], buf[idx + 1 :]
            if piece:
                yield piece.decode("utf-8", "replace")


async def iter_progress_tokens_async(stream) -> AsyncIterator[str]:
    """Async variant of `iter_progress_tokens` for asyncio StreamReader."""
    buf = b""
    while True:
        chunk = await stream.read(256)
        if not chunk:
            if buf:
                yield buf.decode("utf-8", "replace")
            return
        buf += chunk
        while True:
            idx_r = buf.find(b"\r")
            idx_n = buf.find(b"\n")
            if idx_r < 0 and idx_n < 0:
                break
            if idx_r < 0:
                idx = idx_n
            elif idx_n < 0:
                idx = idx_r
            else:
                idx = min(idx_r, idx_n)
            piece, buf = buf[:idx], buf[idx + 1 :]
            if piece:
                yield piece.decode("utf-8", "replace")


def parse_rar_percent(text: str) -> float | None:
    matches = _RAR_PCT.findall(text)
    if not matches:
        return None
    value = float(matches[-1])
    if 0.0 <= value <= 100.0:
        return value
    return None


def _prune_samples(samples: list[tuple[float, float]], now: float) -> None:
    cutoff = now - _SAMPLE_WINDOW_SEC
    while len(samples) >= 2 and samples[0][0] < cutoff:
        samples.pop(0)


def _rate_from_samples(samples: list[tuple[float, float]]) -> float | None:
    """Return units/sec from oldest→newest sample in the window."""
    if len(samples) < 2:
        return None
    t0, v0 = samples[0]
    t1, v1 = samples[-1]
    dt = t1 - t0
    if dt < 0.4 or v1 <= v0:
        return None
    return (v1 - v0) / dt


class ProgressReporter:
    """Live 0–100% bar; ETA from recent percent/byte growth rates."""

    def __init__(
        self,
        title: str,
        *,
        clock: Callable[[], float] = time.monotonic,
        stream: TextIO | None = None,
        on_update: Callable[[ProgressState], None] | None = None,
        log: logging.Logger | None = None,
    ) -> None:
        self.title = title
        self._clock = clock
        self._stream = stream if stream is not None else sys.stdout
        self._on_update = on_update
        self._log = log if log is not None else logger
        self._lock = threading.Lock()
        self._tty = bool(getattr(self._stream, "isatty", lambda: False)())
        self._started = self._clock()
        self._percent = 0.0
        self._phase = "starting"
        self._last_draw_t = 0.0
        self._last_log_bucket = -1
        self._finished = False
        self._last_line = ""
        self._bytes_done = 0
        self._bytes_total = 0
        self._pct_samples: list[tuple[float, float]] = []
        self._byte_samples: list[tuple[float, float]] = []
        self._stop_hb = threading.Event()
        global _ACTIVE
        with _ACTIVE_LOCK:
            _ACTIVE = self
        self.update(0.0, "starting")
        self._hb_thread: threading.Thread | None = None
        if self._tty:
            self._hb_thread = threading.Thread(
                target=self._heartbeat_loop, name="progress-hb", daemon=True
            )
            self._hb_thread.start()

    @property
    def live(self) -> bool:
        return self._tty and not self._finished

    def redraw(self) -> None:
        if not self.live:
            return
        with self._lock:
            line = self._snapshot_locked().format_line()
            self._last_line = line
        self._write_bar(line)

    @property
    def state(self) -> ProgressState:
        with self._lock:
            return self._snapshot_locked()

    def _snapshot_locked(self) -> ProgressState:
        return ProgressState(
            title=self.title,
            phase=self._phase,
            percent=self._percent,
            elapsed_sec=max(0.0, self._clock() - self._started),
            eta_sec=self._eta_locked(),
        )

    def update(self, percent: float, phase: str = "") -> ProgressState:
        with self._lock:
            state = self._update_locked(percent, phase)
            callback = self._on_update
        if callback is not None:
            callback(state)
        return state

    def update_bytes(
        self,
        done: int,
        total: int,
        phase: str = "",
        *,
        map_start: float | None = None,
    ) -> ProgressState:
        """Drive percent + ETA from output byte growth (PAR2 write / RAR volumes).

        ``map_start``: if set (e.g. 50 for PAR2 write), map done/total onto
        ``[map_start, 98]`` so earlier phases keep their share of the bar.
        """
        with self._lock:
            total = max(0, int(total))
            done = max(0, min(int(done), total if total else int(done)))
            now = self._clock()
            prev = self._bytes_done
            self._bytes_done = done
            self._bytes_total = total
            if done > prev or not self._byte_samples:
                self._byte_samples.append((now, float(done)))
                _prune_samples(self._byte_samples, now)

            if total > 0:
                if map_start is not None:
                    start = max(0.0, min(98.0, float(map_start)))
                    pct = start + (98.0 - start) * (done / total)
                else:
                    pct = min(99.0, 100.0 * done / total)
            else:
                pct = self._percent
            state = self._update_locked(pct, phase or self._phase, record_pct=True)
            callback = self._on_update
        if callback is not None:
            callback(state)
        return state

    def _update_locked(
        self, percent: float, phase: str = "", *, record_pct: bool = True
    ) -> ProgressState:
        now = self._clock()
        pct = max(0.0, min(100.0, float(percent)))
        if pct + 0.05 < self._percent and pct < 99.0:
            pct = self._percent
        advanced = pct > self._percent + 0.01
        self._percent = max(self._percent, pct)
        if phase:
            self._phase = phase
        if record_pct and (advanced or not self._pct_samples):
            self._pct_samples.append((now, self._percent))
            _prune_samples(self._pct_samples, now)
        state = self._snapshot_locked()
        self._draw(state, now)
        return state

    def consume_par2(self, text: str) -> ProgressState | None:
        parsed = parse_par2_progress(text)
        if parsed is None:
            return None
        phase, phase_pct = parsed
        return self.update(par2_overall_percent(phase, phase_pct), phase)

    def finish(self, ok: bool = True) -> ProgressState:
        self._stop_hb.set()
        phase = "done" if ok else self._phase
        state = self.update(100.0 if ok else self._percent, phase)
        with self._lock:
            self._finished = True
        if self._tty:
            try:
                self._stream.write("\n")
                self._stream.flush()
            except OSError:
                pass
        with _ACTIVE_LOCK:
            global _ACTIVE
            if _ACTIVE is self:
                _ACTIVE = None
        elapsed = format_duration(state.elapsed_sec)
        if ok:
            self._log.info("%s finished in %s", self.title, elapsed)
        else:
            self._log.warning("%s stopped at %.1f%% after %s", self.title, state.percent, elapsed)
        return state

    def _eta_locked(self) -> float | None:
        """Remaining time from recent rates — recalculated, never a stuck countdown."""
        if self._percent >= 99.95:
            return 0.0
        elapsed = max(1e-6, self._clock() - self._started)
        remaining_pct = max(0.0, 100.0 - self._percent)
        if remaining_pct <= 0:
            return 0.0
        if self._percent < 0.5 or elapsed < 1.0:
            return None

        writing = self._phase.lower().startswith("writ")
        remain_b = float(self._bytes_total - self._bytes_done) if self._bytes_total else 0.0

        # Writing recovery / RAR volumes: ETA from measured byte throughput.
        if self._bytes_total > 0 and remain_b > 0:
            rate = _rate_from_samples(self._byte_samples)
            if rate and rate > 0:
                return max(1.0, (remain_b / rate) * 1.05)
            if self._byte_samples:
                t0, b0 = self._byte_samples[0]
                dt = max(1e-6, self._clock() - t0)
                grown = max(0.0, float(self._bytes_done) - b0)
                if grown > 0:
                    return max(1.0, (remain_b / (grown / dt)) * 1.05)

        candidates: list[float] = []
        rate_pct = _rate_from_samples(self._pct_samples)
        if rate_pct and rate_pct > 0:
            candidates.append((remaining_pct / rate_pct) * 1.05)
        candidates.append((elapsed / self._percent) * remaining_pct * 1.05)

        # During Processing, take the larger estimate so the coming write phase
        # is not reported as "ETA 3s".
        if writing:
            return max(1.0, min(candidates) if candidates else 1.0)
        return max(1.0, max(candidates))

    def _heartbeat_loop(self) -> None:
        """Redraw elapsed + recalculated ETA once per second."""
        while not self._stop_hb.wait(1.0):
            with self._lock:
                if self._finished:
                    return
                now = self._clock()
                _prune_samples(self._pct_samples, now)
                _prune_samples(self._byte_samples, now)
                state = self._snapshot_locked()
                self._last_draw_t = 0.0
            self._draw(state, self._clock())

    def _write_bar(self, line: str) -> None:
        try:
            self._stream.write("\r" + line.ljust(_BAR_WIDTH))
            self._stream.flush()
        except OSError:
            pass

    def _draw(self, state: ProgressState, now: float) -> None:
        bucket = int(state.percent // 5)
        if not self._tty:
            if bucket != self._last_log_bucket and (bucket > 0 or state.percent == 0):
                self._last_log_bucket = bucket
                self._log.info("%s", state.format_line())
            return
        if now - self._last_draw_t < 0.12 and state.percent < 100.0:
            return
        self._last_draw_t = now
        line = state.format_line()
        self._last_line = line
        self._write_bar(line)
