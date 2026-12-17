"""NNTP connection pool with reconnect/backoff (max CONNECTIONS)."""

from __future__ import annotations

import logging
import ssl
import threading
import time
from collections import deque
from typing import Deque

from pypostx.config import Settings
from pypostx.nntp import ConnState, NntpConnection, NntpError
from pypostx.utils import backoff_delay, scrub_secrets

logger = logging.getLogger("pypostx.connections")


def _default_nntp_context() -> ssl.SSLContext:
    """Verified TLS with hostname check and a 1.2 floor (no SSLv3/TLS1.0/1.1)."""
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


class ConnectionPool:
    def __init__(self, settings: Settings, ssl_context: ssl.SSLContext | None = None) -> None:
        if not settings.nntp_ssl and not settings.nntp_allow_plaintext:
            raise NntpError(
                "refusing plaintext NNTP: nntp_ssl = false would send "
                "AUTHINFO PASS in the clear. Set nntp_allow_plaintext = true "
                "in PyPostX.conf to accept that risk."
            )
        self.settings = settings
        self.ssl_context = ssl_context or _default_nntp_context()
        self._lock = threading.Condition()
        self._all: list[NntpConnection] = []
        self._idle: Deque[NntpConnection] = deque()
        self._failed: list[NntpConnection] = []
        self._reviving: set[int] = set()
        self._stop = threading.Event()
        self._backoff_attempt = 0
        self._next_retry_at = 0.0
        self.server_unreachable = False
        self._started = False
        self._refill_thread: threading.Thread | None = None

    @property
    def total(self) -> int:
        return len(self._all)

    def _up_down_locked(self) -> tuple[int, int]:
        down = len(self._failed)
        up = len(self._all) - down - len(self._reviving)
        return max(0, up), down

    @property
    def healthy_count(self) -> int:
        with self._lock:
            up, _down = self._up_down_locked()
            return up

    def stats(self) -> tuple[int, int]:
        with self._lock:
            up, _down = self._up_down_locked()
            return up, len(self._all)

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
            for i in range(self.settings.connections):
                conn = NntpConnection(
                    conn_id=i + 1,
                    host=self.settings.nntp_host,
                    port=self.settings.nntp_port,
                    username=self.settings.nntp_user,
                    password=self.settings.nntp_pass,
                    use_ssl=self.settings.nntp_ssl,
                    timeout=self.settings.nntp_timeout_sec,
                    ssl_context=self.ssl_context,
                )
                self._all.append(conn)
                try:
                    conn.connect()
                    self._idle.append(conn)
                except Exception as exc:
                    conn.last_error = scrub_secrets(str(exc), [self.settings.nntp_pass])
                    self._failed.append(conn)
                    logger.warning("Initial connect failed for conn#%s", conn.conn_id)
            if not self._idle:
                self.server_unreachable = True
                self._schedule_backoff_locked()
            else:
                self.server_unreachable = False
                self._backoff_attempt = 0
        self._refill_thread = threading.Thread(
            target=self._refill_loop, name="nntp-refill", daemon=True
        )
        self._refill_thread.start()

    def _max_parallel_revive(self) -> int:
        return max(1, self.settings.threads)

    def _take_failed_for_revive_locked(self) -> NntpConnection | None:
        if not self._failed:
            return None
        if time.monotonic() < self._next_retry_at:
            return None
        if len(self._reviving) >= self._max_parallel_revive():
            return None
        conn = self._failed.pop(0)
        self._reviving.add(conn.conn_id)
        return conn

    def _refill_loop(self) -> None:
        """Reconnect leftover failed sockets while upload already continues."""
        while not self._stop.wait(0.5):
            with self._lock:
                conn = self._take_failed_for_revive_locked()
            if conn is not None:
                self._revive_one(conn)

    def acquire(self, timeout: float = 30.0) -> NntpConnection:
        deadline = time.monotonic() + timeout
        while not self._stop.is_set():
            revive: NntpConnection | None = None
            stale: NntpConnection | None = None
            with self._lock:
                if self._idle:
                    conn = self._idle.popleft()
                    idle_for = time.monotonic() - conn.last_used_at
                    if (
                        conn.last_used_at > 0
                        and idle_for > self.settings.nntp_max_idle_sec
                    ):
                        # Provider often drops idle TLS; refresh before POST.
                        stale = conn
                    else:
                        return conn
                else:
                    revive = self._take_failed_for_revive_locked()
                    if revive is None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            _up, down = self._up_down_locked()
                            raise NntpError(
                                f"timed out waiting for NNTP connection ({down}/{len(self._all)} down)"
                            )
                        wait_for = min(1.0, remaining)
                        until_retry = self._next_retry_at - time.monotonic()
                        if until_retry > 0:
                            wait_for = min(wait_for, until_retry)
                        self._lock.wait(timeout=max(0.05, wait_for))
                        continue
            if stale is not None:
                if self._revive_one(stale):
                    with self._lock:
                        try:
                            self._idle.remove(stale)
                            return stale
                        except ValueError:
                            if self._idle:
                                return self._idle.popleft()
                continue
            if revive is None:
                continue
            self._revive_one(revive)
        raise NntpError("connection pool is stopping")

    def kick_reconnect(self) -> None:
        """Allow refill to retry failed sockets immediately (watchdog)."""
        with self._lock:
            self._next_retry_at = 0.0
            self._lock.notify_all()

    def preflight(self) -> None:
        """Refresh idle sockets before a long upload (after RAR/PAR2 gaps)."""
        stale: list[NntpConnection] = []
        with self._lock:
            now = time.monotonic()
            kept: Deque[NntpConnection] = deque()
            while self._idle:
                conn = self._idle.popleft()
                if conn.last_used_at > 0 and now - conn.last_used_at > self.settings.nntp_max_idle_sec:
                    stale.append(conn)
                else:
                    kept.append(conn)
            self._idle = kept
        if stale:
            logger.info(
                "Preflight: refreshing %s idle NNTP connection(s) older than %.0fs",
                len(stale),
                self.settings.nntp_max_idle_sec,
            )
        ok = 0
        for conn in stale:
            if self._stop.is_set():
                return
            if self._revive_one(conn, quiet=True):
                ok += 1
        if stale:
            up, total = self.stats()
            logger.info(
                "Preflight done: refreshed %s/%s (%s/%s up)",
                ok,
                len(stale),
                up,
                total,
            )

    def _revive_one(self, conn: NntpConnection, *, quiet: bool = False) -> bool:
        try:
            conn._set(ConnState.RECONNECTING)
            conn.connect()
        except Exception as exc:
            conn.last_error = scrub_secrets(str(exc), [self.settings.nntp_pass])
            with self._lock:
                self._reviving.discard(conn.conn_id)
                if conn not in self._failed:
                    self._failed.append(conn)
                self._schedule_backoff_locked()
                up, _down = self._up_down_locked()
                logger.warning(
                    "Reconnect failed for conn#%s (%s/%s up)",
                    conn.conn_id,
                    up,
                    len(self._all),
                )
            return False
        with self._lock:
            self._reviving.discard(conn.conn_id)
            self._idle.append(conn)
            self.server_unreachable = False
            # Only clear backoff when the pool is largely healthy again —
            # a single lucky reconnect while many are down was thrashing the provider.
            up, _down = self._up_down_locked()
            if up >= max(1, len(self._all) // 2) and not self._failed:
                self._backoff_attempt = 0
                self._next_retry_at = 0.0
            if quiet:
                logger.debug(
                    "Reconnected conn#%s (%s/%s up)",
                    conn.conn_id,
                    up,
                    len(self._all),
                )
            else:
                logger.info(
                    "Reconnected conn#%s (%s/%s up)",
                    conn.conn_id,
                    up,
                    len(self._all),
                )
            self._lock.notify_all()
        return True

    def release(self, conn: NntpConnection, *, failed: bool = False) -> None:
        with self._lock:
            if failed or conn.state == ConnState.FAILED:
                if conn not in self._failed:
                    self._failed.append(conn)
                if not self._idle:
                    self.server_unreachable = True
                self._schedule_backoff_locked()
            else:
                if conn.state != ConnState.IDLE:
                    try:
                        conn.ensure_ready()
                    except Exception:
                        if conn not in self._failed:
                            self._failed.append(conn)
                        self._schedule_backoff_locked()
                        self._lock.notify_all()
                        return
                self._idle.append(conn)
                self.server_unreachable = False
                up, _down = self._up_down_locked()
                if up >= max(1, len(self._all) // 2) and not self._failed:
                    self._backoff_attempt = 0
                    self._next_retry_at = 0.0
            self._lock.notify_all()

    def _schedule_backoff_locked(self) -> None:
        now = time.monotonic()
        if now < self._next_retry_at:
            return
        delay = backoff_delay(
            self._backoff_attempt,
            initial=self.settings.reconnect_initial_sec,
            maximum=self.settings.reconnect_max_sec,
            jitter=self.settings.reconnect_jitter_sec,
        )
        self._backoff_attempt += 1
        self._next_retry_at = now + delay
        up, down = self._up_down_locked()
        logger.warning(
            "NNTP reconnect in %.1fs (%s/%s up, attempt %s)",
            delay,
            up,
            len(self._all),
            self._backoff_attempt,
        )

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            self._lock.notify_all()
            for conn in self._all:
                try:
                    conn.close(graceful=False)
                except Exception:
                    pass
            self._idle.clear()
            self._failed.clear()
            self._reviving.clear()
        if self._refill_thread and self._refill_thread.is_alive():
            self._refill_thread.join(timeout=2)
