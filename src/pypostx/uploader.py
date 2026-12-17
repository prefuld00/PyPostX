"""Posting workers: 8 threads sharing a 40-connection NNTP pool."""

from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from pypostx.article import build_article
from pypostx.config import Settings
from pypostx.connections import ConnectionPool
from pypostx.database import Database
from pypostx.jobs import ArticlePlan, ArticleStatus, Job
from pypostx.nntp import NntpError
from pypostx.utils import scrub_secrets, workspace_file_name, is_under

logger = logging.getLogger("pypostx.uploader")

_CONN_DROP_MARKERS = (
    "connection closed",
    "broken pipe",
    "reset by peer",
    "connection reset",
    "unexpected_eof",
    "eof occurred",
    "ssl:",
    "temporarily unavailable",
)


def _is_connection_drop(err: str) -> bool:
    """True for dead sockets mid-POST — not for pool acquire timeouts."""
    low = err.lower()
    if "timed out waiting for nntp connection" in low:
        return False
    if "read timed out" in low or "the read operation timed out" in low:
        return True
    return any(m in low for m in _CONN_DROP_MARKERS)


@dataclass
class UploadProgress:
    last_success_at: float | None = None
    last_bytes: int = 0
    bytes_window: int = 0
    window_started: float = field(default_factory=time.monotonic)
    current_job_id: str | None = None
    current_article: str | None = None
    last_error: str | None = None

    @property
    def bytes_per_sec(self) -> float:
        elapsed = time.monotonic() - self.window_started
        if elapsed <= 0:
            return 0.0
        return self.bytes_window / elapsed


class ArticleUploader:
    def __init__(
        self,
        *,
        settings: Settings,
        db: Database,
        pool: ConnectionPool,
        progress: UploadProgress | None = None,
        on_progress: Callable[[UploadProgress], None] | None = None,
        disk_gate: Callable[[], bool] | None = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.pool = pool
        self.progress = progress or UploadProgress()
        self.on_progress = on_progress
        self.disk_gate = disk_gate
        self._article_q: queue.Queue[ArticlePlan | None] = queue.Queue(
            maxsize=settings.article_queue_max
        )
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._done = 0
        self._failures = 0
        self._pending = 0
        self._workers: list[threading.Thread] = []
        self._file_paths: dict[str, Path] = {}
        self._file_sizes: dict[str, int] = {}
        self._job: Job | None = None

    def stop(self) -> None:
        self._stop.set()
        for _ in self._workers:
            try:
                self._article_q.put_nowait(None)
            except queue.Full:
                break

    def upload_job(self, job: Job, workspace: Path) -> bool:
        """Post pending articles. Returns True if every article is SUCCESS."""
        self._stop.clear()
        self._job = job
        self.progress.current_job_id = job.job_id
        self.progress.last_success_at = None
        # Refresh sockets that sat idle through RAR/PAR2 (providers drop idle TLS).
        try:
            self.pool.preflight()
        except Exception as exc:
            logger.warning(
                "Pool preflight before upload: %s",
                scrub_secrets(str(exc), self._secrets()),
            )
        ws_root = workspace.resolve()
        if job.files:
            files = []
            for raw_name in job.files:
                name = workspace_file_name(raw_name)
                path = (workspace / name).resolve()
                if not is_under(path, ws_root) and path != ws_root:
                    raise ValueError(f"upload file escapes workspace: {raw_name!r}")
                if path.is_file() and not path.is_symlink():
                    files.append(path)
        else:
            files = [
                p
                for p in workspace.iterdir()
                if p.is_file() and not p.is_symlink()
            ]
        self._file_paths = {p.name: p for p in files}
        self._file_sizes = {p.name: p.stat().st_size for p in files}

        for _round in range(self.settings.upload_rounds):
            pending = self.db.list_pending_articles(job.job_id)
            if not pending:
                self.db.refresh_job_article_counts(job.job_id)
                return True
            logger.info(
                "Upload round %s/%s for job %s (%s pending)",
                _round + 1,
                self.settings.upload_rounds,
                job.job_id,
                len(pending),
            )
            self._reset_articles_for_retry(pending)
            ok = self._run_upload_pass(job, pending)
            self.db.refresh_job_article_counts(job.job_id)
            left = self.db.list_pending_articles(job.job_id)
            if not left:
                return True
            if self._stop.is_set():
                return False
            if not ok:
                time.sleep(self.settings.upload_round_backoff_sec)
        return not self.db.list_pending_articles(job.job_id)

    def _reset_articles_for_retry(self, pending: list[ArticlePlan]) -> None:
        for art in pending:
            if art.status == ArticleStatus.FAILED:
                self.db.update_article(art.job_id, art.article_index, status=ArticleStatus.PENDING)

    def _run_upload_pass(self, job: Job, pending: list[ArticlePlan]) -> bool:
        self._done = 0
        self._failures = 0
        self._pending = len(pending)
        self._workers = []
        self._article_q = queue.Queue(maxsize=self.settings.article_queue_max)
        for i in range(self.settings.threads):
            t = threading.Thread(
                target=self._worker_loop,
                name=f"poster-{i+1}",
                daemon=True,
            )
            self._workers.append(t)
            t.start()
        try:
            for art in pending:
                if self._stop.is_set():
                    break
                self._article_q.put(art)
        finally:
            for _ in self._workers:
                self._article_q.put(None)
            for t in self._workers:
                t.join(timeout=120)
        return self._failures == 0 and self._done == len(pending)

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                item = self._article_q.get(timeout=1.0)
            except queue.Empty:
                continue
            if item is None:
                return
            try:
                self._post_with_retry(item)
            except Exception as exc:
                err = scrub_secrets(str(exc), self._secrets())
                logger.error("Worker error on article %s: %s", item.article_index, err)
                self.db.update_article(
                    item.job_id,
                    item.article_index,
                    status=ArticleStatus.FAILED,
                    last_error=err,
                )
                with self._lock:
                    self._failures += 1
                    self.progress.last_error = err
            finally:
                self._article_q.task_done()

    def _secrets(self) -> list[str]:
        secrets = [self.settings.nntp_pass]
        if self._job and self._job.archive_password:
            secrets.append(self._job.archive_password)
        return secrets

    def _wait_for_healthy_pool(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while not self._stop.is_set() and time.monotonic() < deadline:
            if self.pool.healthy_count > 0 and not self.pool.server_unreachable:
                return
            time.sleep(0.5)

    def _post_with_retry(self, plan: ArticlePlan) -> None:
        job = self._job
        assert job is not None
        path = self._file_paths.get(plan.file_name)
        if path is None:
            raise FileNotFoundError(f"article file missing: {plan.file_name}")
        last_err = "unknown"
        for attempt in range(1, self.settings.retry + 1):
            if self._stop.is_set():
                return
            if self.disk_gate is not None and not self.disk_gate():
                return
            built = build_article(
                plan=plan,
                file_path=path,
                settings=self.settings,
                job_poster=job.poster_from,
            )
            self.db.update_article(
                plan.job_id,
                plan.article_index,
                attempt=attempt,
                message_id=built.message_id,
                status=ArticleStatus.POSTING,
            )
            label = f"{plan.file_name}:{plan.part}/{plan.part_total}"
            self.progress.current_article = label
            conn = None
            failed = False
            try:
                conn = self.pool.acquire(
                    timeout=self.settings.reconnect_max_sec + self.settings.nntp_timeout_sec + 30
                )
                conn.post_article(built.headers + built.body)
                self.db.update_article(
                    plan.job_id,
                    plan.article_index,
                    status=ArticleStatus.SUCCESS,
                    message_id=built.message_id,
                    bytes_posted=plan.size,
                    last_error=None,
                    attempt=attempt,
                )
                now = time.monotonic()
                with self._lock:
                    self._done += 1
                    self.progress.last_success_at = now
                    self.progress.last_bytes = plan.size
                    if now - self.progress.window_started > 2.0:
                        self.progress.bytes_window = plan.size
                        self.progress.window_started = now
                    else:
                        self.progress.bytes_window += plan.size
                logger.info("Posted article %s/%s (%s)", plan.part, plan.part_total, label)
                if self.on_progress:
                    try:
                        self.on_progress(self.progress)
                    except Exception:
                        try:
                            logger.exception("Upload progress callback failed")
                        except Exception:
                            pass
                return
            except Exception as exc:
                failed = True
                last_err = scrub_secrets(str(exc), self._secrets())
                self.progress.last_error = last_err
                logger.warning(
                    "Article %s attempt %s failed: %s",
                    plan.article_index,
                    attempt,
                    last_err,
                )
                if isinstance(exc, NntpError):
                    pass
            finally:
                if conn is not None:
                    self.pool.release(conn, failed=failed)
            if attempt < self.settings.retry and _is_connection_drop(last_err):
                # Don't burn all retries in a few seconds while the pool is dying.
                self._wait_for_healthy_pool(
                    min(30.0, self.settings.reconnect_initial_sec * 4)
                )
                time.sleep(min(2.0 * attempt, 10.0))
        self.db.update_article(
            plan.job_id,
            plan.article_index,
            status=ArticleStatus.FAILED,
            last_error=last_err,
            attempt=self.settings.retry,
        )
        with self._lock:
            self._failures += 1
        if self.on_progress:
            try:
                self.on_progress(self.progress)
            except Exception:
                try:
                    logger.exception("Upload progress callback failed")
                except Exception:
                    pass
