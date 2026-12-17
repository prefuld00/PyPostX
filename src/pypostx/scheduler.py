"""Job scheduler / preparation / posting orchestration."""

from __future__ import annotations

import hashlib
import json
import logging
import queue
import threading
import time
import uuid
from pathlib import Path

from pypostx.article import plan_job_articles
from pypostx.config import Settings
from pypostx.connections import ConnectionPool
from pypostx.database import Database
from pypostx.history import HistoryWriter
from pypostx.jobs import (
    ArticleStatus,
    HealthState,
    Job,
    JobState,
    PAR2_IN_PROGRESS_STATES,
    RAR_IN_PROGRESS_STATES,
    RAR_VALID_STATES,
    RuntimeStatus,
    UPLOAD_STATES,
)
from pypostx.monitor import DirectoryMonitor, StableSource
from pypostx.nntp import NntpError
from pypostx.newznab import NewznabError, upload_after_usenet
from pypostx.nzb import build_nzb_xml, verify_nzb, write_nzb_atomic
from pypostx.par2 import check_par2_available, generate_par2
from pypostx.post_check import verify_and_repair
from pypostx.processes import request_shutdown
from pypostx.progress import ProgressState
from pypostx.rar import check_rar_available, create_encrypted_rar
from pypostx.recovery import recover_jobs
from pypostx.sfv_preflight import (
    ErrorMoveError,
    FileFingerprint,
    SfvPreflightError,
    move_source_to_error,
    run_sfv_preflight,
    verify_fingerprints,
)
from pypostx.uploader import ArticleUploader, UploadProgress
from pypostx.logging_setup import register_secret
from pypostx.utils import (
    RUNTIME_DISK_RESERVE_BYTES,
    atomic_write_text,
    ensure_runtime_dirs,
    free_disk_bytes,
    is_no_space_error,
    random_archive_name,
    random_archive_password,
    random_from_header,
    required_prep_bytes,
    safe_archive_stem,
    safe_rmtree,
    safe_unlink,
    scrub_secrets,
    utc_now_iso,
    wait_for_disk_space,
)
from pypostx.watchdog import Watchdog, WatchdogSnapshot
from pypostx.workspace import WorkspaceManager

logger = logging.getLogger("pypostx.scheduler")


class BotEngine:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        ensure_runtime_dirs(settings)
        self.db = Database(settings.db_path, mode=settings.db_mode)
        self.history = HistoryWriter(settings.history_path, mode=settings.history_mode)
        self.workspace = WorkspaceManager(settings.tmp_dir, self.db)
        self.pool = ConnectionPool(settings)
        self.progress = UploadProgress()
        self.health = HealthState.STARTING
        self.started_at = time.monotonic()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._status_io_lock = threading.Lock()
        self._job_q: queue.Queue[str | None] = queue.Queue(maxsize=settings.job_queue_max)
        self._active_jobs: set[str] = set()
        self._prep_sem = threading.Semaphore(settings.prepare_concurrency)
        self._workers: list[threading.Thread] = []
        self._last_status_write = 0.0
        self._last_status_error_log = 0.0
        self._disk_wait_lock = threading.Lock()
        self._disk_exhausted = threading.Event()
        self._last_disk_wait_log = 0.0
        self._last_error: str | None = None
        self._prep_progress: ProgressState | None = None
        self._last_activity_at = time.monotonic()
        self._work_phase = "idle"
        # job_id → fingerprints captured at SFV PASS (TOCTOU guard before RAR)
        self._sfv_fingerprints: dict[str, tuple[FileFingerprint, ...]] = {}
        self.monitor = DirectoryMonitor(settings, on_stable=self._on_stable_file)
        self.watchdog = Watchdog(
            settings,
            get_snapshot=self._watchdog_snapshot,
            on_stuck=self._on_stuck,
        )

    def start(self) -> None:
        if self.settings.compress:
            check_rar_available(self.settings.rar_path)
        if self.settings.par2_enabled:
            check_par2_available(self.settings.par2_path)
        self.health = HealthState.STARTING
        self.pool.start()
        self._update_health_from_pool()
        recovered = recover_jobs(
            self.db, self.workspace, par2_required=self.settings.par2_enabled
        )
        for job in self.db.list_jobs():
            register_secret(job.archive_password)
        for key in self.settings.newznab_apikeys():
            register_secret(key)
        for job in recovered:
            self._enqueue_job_id(job.job_id)
        self.monitor.start()
        t = threading.Thread(target=self._scheduler_loop, name="scheduler", daemon=True)
        self._workers.append(t)
        t.start()
        self.watchdog.start()
        self._write_status()
        logger.info("PyPostX %s started", self.settings.version)

    def stop(self) -> None:
        logger.info("Stopping PyPostX")
        self.health = HealthState.STOPPING
        self._stop.set()
        request_shutdown()
        self.monitor.stop()
        self.watchdog.stop()
        try:
            self._job_q.put_nowait(None)
        except queue.Full:
            pass
        for t in self._workers:
            t.join(timeout=2)
        self.pool.close()
        try:
            self._write_status()
        except Exception:
            logger.exception("Failed to write status during shutdown")
        try:
            self.db.close()
        except Exception:
            logger.exception("Failed to close database during shutdown")

    def _secrets(self) -> list[str]:
        return [self.settings.nntp_pass]

    def _on_stable_file(self, item: StableSource) -> None:
        path = str(item.path.resolve())
        existing = self.db.find_active_by_source(path)
        if existing:
            logger.info("Skipping already-active source %s (job %s)", item.path.name, existing.job_id)
            return
        job = self._create_job(item)
        self._enqueue_job_id(job.job_id)

    def _quick_hash(self, path: Path) -> str:
        h = hashlib.sha256()
        if path.is_dir():
            files = sorted(
                p
                for p in path.rglob("*")
                if p.is_file() and not p.is_symlink() and not p.name.startswith(".")
            )
            for p in files[:32]:
                h.update(str(p.relative_to(path)).encode("utf-8", "replace"))
                try:
                    h.update(str(p.stat().st_size).encode())
                    with open(p, "rb") as fh:
                        h.update(fh.read(64 * 1024))
                except OSError:
                    continue
            return h.hexdigest()
        with open(path, "rb") as fh:
            h.update(fh.read(1024 * 1024))
        return h.hexdigest()

    def _archive_name_for(self, source: Path, job_id: str) -> str:
        if self.settings.gen_name:
            return random_archive_name(self.settings.length_name)
        stem = safe_archive_stem(source, self.settings.length_name)
        if not self.workspace.path_for(stem).exists():
            return stem
        suffix = job_id.replace("-", "")[:8]
        keep = max(1, self.settings.length_name - len(suffix) - 1)
        return f"{stem[:keep]}_{suffix}"

    def _create_job(self, item: StableSource) -> Job:
        job_id = str(uuid.uuid4())
        archive_name = self._archive_name_for(item.path, job_id)
        password = (
            random_archive_password(self.settings.length_pass) if self.settings.gen_pass else ""
        )
        poster = random_from_header(self.settings.from_local_length, self.settings.msg_id_signature)
        workspace = str(self.workspace.path_for(archive_name))
        now = utc_now_iso()
        try:
            source_hash = self._quick_hash(item.path)
        except OSError:
            source_hash = None
        kind = "folder" if item.is_dir else "file"
        job = Job(
            job_id=job_id,
            source_path=str(item.path.resolve()),
            source_size=item.size,
            source_mtime=item.mtime,
            source_hash=source_hash,
            archive_name=archive_name,
            archive_password=password,
            workspace=workspace,
            state=JobState.QUEUED,
            created_at=now,
            updated_at=now,
            poster_from=poster if self.settings.gen_from else None,
            groups=self.settings.groups_csv,
        )
        self.db.insert_job(job)
        register_secret(password)
        logger.info(
            "Job created %s for %s %s archive=%s",
            job_id,
            kind,
            item.path.name,
            archive_name,
        )
        return job

    def _enqueue_job_id(self, job_id: str) -> None:
        try:
            self._job_q.put(job_id, timeout=5)
        except queue.Full:
            # Backpressure only — never spam normal runs; visible with --fulldebug.
            if self.settings.full_debug:
                logger.debug("Job queue full; will retry enqueue for %s", job_id)
            threading.Timer(2.0, lambda: self._enqueue_job_id(job_id)).start()

    def _scheduler_loop(self) -> None:
        while not self._stop.is_set():
            self._write_status()
            try:
                job_id = self._job_q.get(timeout=1.0)
            except queue.Empty:
                continue
            if job_id is None:
                return
            # One file at a time: RAR → PAR2 → upload → next file.
            self._process_job(job_id)

    def _wait_for_prep_disk(self, job: Job) -> bool:
        """Read free space on tmp_dir; wait until RAR/PAR2 budget fits. False if stopping.

        Required free bytes = ``source_size * disk_space_multiplier + min_free_bytes``.
        ``min_free_bytes`` stays reserved so the OS keeps working headroom.
        """
        name = Path(job.source_path).name
        while not self._stop.is_set():
            needed = required_prep_bytes(job.source_size, self.settings)
            free = free_disk_bytes(self.settings.tmp_dir)
            if free >= needed:
                if self.health == HealthState.PAUSED:
                    self._clear_disk_pause_health()
                logger.info(
                    "Disk OK for %s: free=%d needed=%d "
                    "(source×%.1f + min_free=%d OS reserve)",
                    name,
                    free,
                    needed,
                    self.settings.disk_space_multiplier,
                    self.settings.min_free_bytes,
                )
                return True
            self.health = HealthState.PAUSED
            self.db.update_job(
                job.job_id, state=JobState.PREPARATION_PAUSED, error="PREPARATION_PAUSED"
            )
            logger.warning(
                "Disk space low for %s: free=%d needed=%d "
                "(source×%.1f + min_free=%d OS reserve); waiting before RAR/PAR2",
                name,
                free,
                needed,
                self.settings.disk_space_multiplier,
                self.settings.min_free_bytes,
            )
            time.sleep(5)
        return False

    def _runtime_disk_paths(self) -> tuple[Path, ...]:
        return (self.settings.data_dir, self.settings.log_dir, self.settings.tmp_dir)

    def _runtime_disk_free(self) -> int:
        frees: list[int] = []
        for path in self._runtime_disk_paths():
            try:
                frees.append(free_disk_bytes(path))
            except OSError:
                frees.append(0)
        return min(frees) if frees else 0

    def _pause_until_disk_free(self, reason: str) -> bool:
        """Pause the bot until runtime disk reserve is free again. False if stopping."""
        needed = RUNTIME_DISK_RESERVE_BYTES
        with self._disk_wait_lock:
            def on_waiting(free: int, required: int) -> None:
                self.health = HealthState.PAUSED
                self._disk_exhausted.set()
                self._last_error = (
                    f"disk full ({reason}); paused until "
                    f"{required} bytes free (have {free})"
                )
                now = time.monotonic()
                if now - self._last_disk_wait_log >= 60.0:
                    self._last_disk_wait_log = now
                    try:
                        logger.warning(
                            "Disk full (%s): free=%d needed=%d; pausing until space frees",
                            reason,
                            free,
                            required,
                        )
                    except Exception:
                        pass

            ok = wait_for_disk_space(
                self._runtime_disk_paths(),
                needed,
                should_stop=lambda: self._stop.is_set(),
                poll_sec=5.0,
                on_waiting=on_waiting,
            )
            if ok:
                was_exhausted = self._disk_exhausted.is_set()
                self._disk_exhausted.clear()
                if was_exhausted or self.health == HealthState.PAUSED:
                    self._clear_disk_pause_health()
                    try:
                        logger.info(
                            "Disk space recovered (%s); free=%d — resuming",
                            reason,
                            self._runtime_disk_free(),
                        )
                    except Exception:
                        pass
            return ok

    def _clear_disk_pause_health(self) -> None:
        """Leave HealthState.PAUSED so pool-based health can apply again."""
        if self.health == HealthState.STOPPING:
            return
        if self.health == HealthState.PAUSED:
            self.health = HealthState.HEALTHY
        self._update_health_from_pool()

    def _disk_gate(self) -> bool:
        """Upload workers call this before posting; blocks while disk is exhausted."""
        if self._stop.is_set():
            return False
        free = self._runtime_disk_free()
        if free >= RUNTIME_DISK_RESERVE_BYTES and not self._disk_exhausted.is_set():
            return True
        return self._pause_until_disk_free("upload")

    def _process_job(self, job_id: str) -> None:
        with self._lock:
            if job_id in self._active_jobs:
                return
            self._active_jobs.add(job_id)
        try:
            job = self.db.get_job(job_id)
            if job is None:
                return
            self._touch_activity()
            logger.info(
                "Processing job %s (%s) one-at-a-time: prepare then upload",
                job_id,
                Path(job.source_path).name,
            )
            # Clear prior upload markers so watchdog does not treat prep as stuck posting.
            self.progress.current_job_id = None
            self.progress.last_success_at = None
            if job.state in RAR_IN_PROGRESS_STATES:
                self._work_phase = "prep"
                if not self._wait_for_prep_disk(job):
                    return
                self.db.update_job(job_id, state=JobState.QUEUED, error=None)
                if self.settings.sfv_preflight_check:
                    job = self.db.get_job(job_id)
                    if job is None:
                        return
                    if not self._sfv_preflight_gate(job):
                        return
                    job = self.db.get_job(job_id)
                    if job is None:
                        return
                with self._prep_sem:
                    self._prepare(job)
                    job = self.db.get_job(job_id)
                    if job is None:
                        return
                    if job.state in {
                        JobState.ERROR,
                        JobState.FAILED,
                        JobState.SFV_FAILED,
                        JobState.MOVING_TO_ERROR,
                    }:
                        return
                    self._run_par2(job)
                    job = self.db.get_job(job_id)
                    if job is None:
                        return
                    self._finalize_prep(job)
            elif job.state in RAR_VALID_STATES | PAR2_IN_PROGRESS_STATES:
                self._work_phase = "prep"
                if not self._wait_for_prep_disk(job):
                    return
                with self._prep_sem:
                    self._run_par2(job)
                    job = self.db.get_job(job_id)
                    if job is None:
                        return
                    self._finalize_prep(job)
            job = self.db.get_job(job_id)
            if job is None:
                return
            if job.state == JobState.GENERATING_NZB:
                # Upload finished earlier; re-run STAT if enabled, then NZB finalize.
                self._work_phase = "posting"
                self._post_check_then_finalize(job)
            elif job.state == JobState.POST_VERIFYING:
                self._work_phase = "posting"
                self._post_check_then_finalize(job)
            elif job.state in UPLOAD_STATES:
                self._work_phase = "posting"
                self._upload(job)
        except Exception as exc:
            cur = self.db.get_job(job_id)
            err = scrub_secrets(str(exc), self._secrets() + self._job_secrets(job_id))
            logger.exception("Job %s failed: %s", job_id, err)
            self._last_error = err
            # Never roll back COMPLETED (NZB already written), durable POST_PARTIAL,
            # or SFV ERROR (source already relocated / move failed with FAILED).
            marked_failed = False
            if cur is None or cur.state not in {
                JobState.POST_PARTIAL,
                JobState.COMPLETED,
                JobState.ERROR,
            }:
                if cur is not None and cur.state == JobState.FAILED and "ERROR_MOVE_FAILED" in (
                    cur.error or ""
                ):
                    marked_failed = False
                else:
                    self.db.update_job(job_id, state=JobState.FAILED, error=err)
                    marked_failed = True
            elif cur.state == JobState.COMPLETED:
                logger.error(
                    "Job %s already COMPLETED; post-success cleanup error ignored: %s",
                    job_id,
                    err,
                )
            if marked_failed and cur is not None:
                try:
                    self.monitor.forget(Path(cur.source_path))
                except Exception:
                    pass
        finally:
            self._prep_progress = None
            self._work_phase = "idle"
            with self._lock:
                self._active_jobs.discard(job_id)
            self._write_status()

    def _sfv_preflight_gate(self, job: Job) -> bool:
        """Return True if RAR/PAR2/POST may proceed; False if job was stopped."""
        source = Path(job.source_path)
        self.db.update_job(job.job_id, state=JobState.SFV_PREFLIGHT, error=None)
        report = run_sfv_preflight(source)
        if report.ok:
            self._sfv_fingerprints[job.job_id] = report.fingerprints
            self.db.update_job(job.job_id, state=JobState.SFV_VALID, error=None)
            if report.skipped:
                logger.info(
                    "SFV preflight skipped (no referencing SFV): %s",
                    report.job_label,
                )
            else:
                logger.info("SFV preflight passed: %s (%s)", report.job_label, report.summary)
            return True

        detail = report.format_detail()
        logger.error(
            "SFV preflight failed: %s\n%s\nMoving job to error path: %s",
            report.job_label,
            detail,
            self.settings.error_path,
        )
        self.db.update_job(job.job_id, state=JobState.SFV_FAILED, error=detail[:4000])
        self.db.update_job(job.job_id, state=JobState.MOVING_TO_ERROR)
        try:
            dest = move_source_to_error(
                source,
                error_root=self.settings.error_path,
                monitor_dir=self.settings.monitor_dir,
            )
        except ErrorMoveError as exc:
            err = f"SFV preflight FAILED\n{detail}\nERROR_MOVE_FAILED: {exc}"
            logger.error("SFV preflight error move failed for %s: %s", job.job_id, exc)
            self.db.update_job(job.job_id, state=JobState.FAILED, error=err[:4000])
            self._last_error = err[:500]
            try:
                self.monitor.forget(source)
            except Exception:
                pass
            return False

        err = f"SFV preflight FAILED\n{detail}\nMoved to: {dest}"
        self.db.update_job(
            job.job_id,
            state=JobState.ERROR,
            error=err[:4000],
            source_path=str(dest),
        )
        self._last_error = err[:500]
        try:
            self.monitor.forget(source)
        except Exception:
            pass
        self._sfv_fingerprints.pop(job.job_id, None)
        return False

    def _job_secrets(self, job_id: str) -> list[str]:
        job = self.db.get_job(job_id)
        if job and job.archive_password:
            return [job.archive_password]
        return []

    def _prepare(self, job: Job) -> None:
        source = Path(job.source_path)
        fps = self._sfv_fingerprints.get(job.job_id, ())
        if self.settings.sfv_preflight_check and fps:
            try:
                verify_fingerprints(source, fps)
            except SfvPreflightError as exc:
                # Treat as SFV failure after pass — move to error, no RAR
                self.db.update_job(
                    job.job_id,
                    state=JobState.SFV_FAILED,
                    error=exc.report.format_detail()[:4000],
                )
                self.db.update_job(job.job_id, state=JobState.MOVING_TO_ERROR)
                try:
                    dest = move_source_to_error(
                        source,
                        error_root=self.settings.error_path,
                        monitor_dir=self.settings.monitor_dir,
                    )
                    self.db.update_job(
                        job.job_id,
                        state=JobState.ERROR,
                        error=(exc.report.format_detail() + f"\nMoved to: {dest}")[:4000],
                        source_path=str(dest),
                    )
                except ErrorMoveError as move_exc:
                    self.db.update_job(
                        job.job_id,
                        state=JobState.FAILED,
                        error=(
                            exc.report.format_detail()
                            + f"\nERROR_MOVE_FAILED: {move_exc}"
                        )[:4000],
                    )
                self._sfv_fingerprints.pop(job.job_id, None)
                return

        self.db.update_job(job.job_id, state=JobState.RAR_CREATING)
        ws = self.workspace.create(job.archive_name)
        if self.settings.compress:
            create_encrypted_rar(
                settings=self.settings,
                workspace=ws,
                archive_name=job.archive_name,
                source=source,
                password=job.archive_password,
                on_progress=self._on_prep_progress,
            )
        else:
            if source.is_dir():
                raise RuntimeError(
                    "compress=False does not support folder sources "
                    "(nested files would be invisible to the uploader); enable compress"
                )
            logger.info("Job %s: compress=False, staging original source (no RAR)", job.job_id)
            self.workspace.stage_source(job.archive_name, source)
        self._prep_progress = None
        self.db.update_job(job.job_id, state=JobState.RAR_CREATED, workspace=str(ws))
        self.db.update_job(job.job_id, state=JobState.RAR_VALIDATING)
        if self.settings.compress:
            if not self.workspace.validate_rar(job.archive_name):
                raise RuntimeError("RAR validation failed: no readable volumes")
        elif not self.workspace.has_payload(job.archive_name):
            raise RuntimeError("payload copy failed: no readable files")
        self.db.update_job(job.job_id, state=JobState.RAR_VALID)
        self._sfv_fingerprints.pop(job.job_id, None)

    def _run_par2(self, job: Job) -> None:
        if not self.settings.par2_enabled:
            logger.info("Job %s: skipping PAR2 (PAR2_PCT=%s)", job.job_id, self.settings.par2_pct)
            return
        if self.workspace.has_par2(job.archive_name) and self.workspace.has_payload(job.archive_name):
            logger.info("Job %s: PAR2 already valid for finished payload", job.job_id)
            return
        self.db.update_job(job.job_id, state=JobState.PAR2_CREATING)
        generate_par2(
            settings=self.settings,
            workspace=self.workspace.path_for(job.archive_name),
            archive_name=job.archive_name,
            on_progress=self._on_prep_progress,
        )
        self._prep_progress = None
        self.db.update_job(job.job_id, state=JobState.PAR2_CREATED)
        self.db.update_job(job.job_id, state=JobState.PAR2_VALIDATING)
        if not self.workspace.has_par2(job.archive_name):
            raise RuntimeError("PAR2 validation failed: main .par2 missing")
        if not self.workspace.has_payload(job.archive_name):
            raise RuntimeError("payload missing after PAR2; PAR2 must be rebuilt")

    def _finalize_prep(self, job: Job) -> None:
        files = self.workspace.list_upload_files(job.archive_name)
        if not files:
            raise RuntimeError("no upload files after preparation")
        if self.settings.par2_enabled and not self.workspace.has_par2(job.archive_name):
            raise RuntimeError("PAR2 required but missing; refusing to mark prepared")
        names = [p.name for p in files]
        self.db.set_files_list(job.job_id, names)
        plans = plan_job_articles(
            job_id=job.job_id,
            files=files,
            article_size=self.settings.article_size,
        )
        existing = self.db.list_articles(job.job_id)
        if not self._article_plan_matches_files(existing, files):
            successes = [a for a in existing if a.status == ArticleStatus.SUCCESS]
            if successes:
                raise RuntimeError(
                    "payload changed after articles already posted; refusing stale plan "
                    "(fail closed)"
                )
            self.db.replace_article_plan(job.job_id, plans)
            existing = plans
        self.db.update_job(
            job.job_id,
            state=JobState.PREPARATION_COMPLETE,
            article_count=len(existing),
        )

    @staticmethod
    def _article_plan_matches_files(existing: list, files: list[Path]) -> bool:
        """True if article offsets/sizes still describe the on-disk payload exactly."""
        if not existing:
            return False
        by_file: dict[str, list] = {}
        for art in existing:
            by_file.setdefault(art.file_name, []).append(art)
        if set(by_file) != {p.name for p in files}:
            return False
        for path in files:
            arts = sorted(by_file[path.name], key=lambda a: (a.part, a.offset))
            size = path.stat().st_size
            if size <= 0 or not arts:
                return False
            expected = 0
            for art in arts:
                if art.offset != expected or art.size <= 0:
                    return False
                expected += art.size
            if expected != size:
                return False
        return True

    def _upload(self, job: Job) -> None:
        self.db.update_job(job.job_id, state=JobState.POSTING)
        uploader = ArticleUploader(
            settings=self.settings,
            db=self.db,
            pool=self.pool,
            progress=self.progress,
            on_progress=self._on_upload_progress,
            disk_gate=self._disk_gate,
        )
        try:
            complete = uploader.upload_job(job, self.workspace.path_for(job.archive_name))
        except NntpError as exc:
            err = scrub_secrets(str(exc), self._secrets() + [job.archive_password])
            self._last_error = err
            self.db.update_job(job.job_id, state=JobState.POST_PARTIAL, error=err)
            logger.error("Job %s POST_PARTIAL: %s", job.job_id, err)
            return
        if not complete:
            pending = self.db.list_pending_articles(job.job_id)
            err = f"upload incomplete ok={job.successful_article_count} pending={len(pending)}"
            self.db.update_job(job.job_id, state=JobState.FAILED, error=err)
            logger.error("Job %s %s", job.job_id, err)
            try:
                self.monitor.forget(Path(job.source_path))
            except Exception:
                pass
            return
        self._post_check_then_finalize(job)

    def _post_check_then_finalize(self, job: Job) -> None:
        """STAT Message-IDs (optional), then NZB + workspace/original cleanup."""
        workspace = self.workspace.path_for(job.archive_name)
        if self.settings.post_check:
            self.db.update_job(job.job_id, state=JobState.POST_VERIFYING, error=None)
            uploader = ArticleUploader(
                settings=self.settings,
                db=self.db,
                pool=self.pool,
                progress=self.progress,
                on_progress=self._on_upload_progress,
                disk_gate=self._disk_gate,
            )
            secrets = self._secrets() + [job.archive_password]
            try:
                ok = verify_and_repair(
                    settings=self.settings,
                    db=self.db,
                    pool=self.pool,
                    job=job,
                    workspace=workspace,
                    upload_fn=uploader.upload_job,
                    secrets=secrets,
                )
            except NntpError as exc:
                err = scrub_secrets(str(exc), secrets)
                self._last_error = err
                self.db.update_job(job.job_id, state=JobState.POST_PARTIAL, error=err)
                logger.error("Job %s post-check NNTP error: %s", job.job_id, err)
                return
            if not ok:
                pending = self.db.list_pending_articles(job.job_id)
                err = (
                    f"post-check failed: articles not confirmed on server "
                    f"(pending={len(pending)})"
                )
                self._last_error = err
                self.db.update_job(job.job_id, state=JobState.FAILED, error=err)
                logger.error("Job %s %s", job.job_id, err)
                try:
                    self.monitor.forget(Path(job.source_path))
                except Exception:
                    pass
                return
        self._finalize_success(job)

    def _finalize_success(self, job: Job) -> None:
        self.db.update_job(job.job_id, state=JobState.GENERATING_NZB)
        refreshed = self.db.get_job(job.job_id)
        if refreshed is None:
            raise RuntimeError(f"job disappeared during NZB finalize: {job.job_id}")
        job = refreshed
        successful = self.db.list_successful_articles(job.job_id)
        xml = build_nzb_xml(
            job=job,
            successful=successful,
            groups=list(self.settings.groups),
            poster=job.poster_from if not self.settings.obfuscate else job.poster_from,
            password=job.archive_password,
        )
        source_name = Path(job.source_path).name
        nzb_path = write_nzb_atomic(
            output_dir=self.settings.output_dir,
            nzb_name=source_name + ".nzb",
            content=xml,
            mode=0o600,
        )
        verify_nzb(nzb_path)
        self.db.update_job(
            job.job_id,
            state=JobState.COMPLETED,
            nzb_path=str(nzb_path),
            error=None,
        )
        # From here the job is successfully done. History/cleanup must not undo COMPLETED.
        done = self.db.get_job(job.job_id)
        if done is None:
            raise RuntimeError(f"job disappeared after COMPLETED: {job.job_id}")
        job = done
        try:
            self.history.append(job)
        except Exception as exc:
            logger.error(
                "History append failed after COMPLETED (NZB ok): %s",
                scrub_secrets(str(exc), self._secrets() + [job.archive_password]),
            )
        # Indexer upload while the original source still exists (for optional NFO).
        # Failures must not undo COMPLETED — NZB is already on disk.
        if self.settings.newznab_enabled:
            nn_secrets = self._secrets() + [job.archive_password] + self.settings.newznab_apikeys()
            try:
                upload_after_usenet(
                    settings=self.settings,
                    nzb_path=nzb_path,
                    source_path=Path(job.source_path),
                )
            except NewznabError as exc:
                logger.error(
                    "NNTmux nzbadd failed after COMPLETED (NZB ok): %s",
                    scrub_secrets(str(exc), nn_secrets),
                )
            except Exception as exc:
                logger.error(
                    "NNTmux nzbadd unexpected error after COMPLETED: %s",
                    scrub_secrets(str(exc), nn_secrets),
                )
        try:
            self.workspace.cleanup(job.archive_name)
        except Exception as exc:
            logger.error(
                "Workspace cleanup failed after COMPLETED: %s",
                scrub_secrets(str(exc), self._secrets() + [job.archive_password]),
            )
        if self.settings.rm_posted:
            src = Path(job.source_path)
            try:
                if src.is_dir():
                    safe_rmtree(src, expected_parent=self.settings.monitor_dir)
                else:
                    safe_unlink(src, expected_parent=self.settings.monitor_dir)
                logger.info("Original deleted: %s", job.source_path)
            except OSError as exc:
                logger.error("Could not delete original %s: %s", job.source_path, exc)
        try:
            self.monitor.forget(Path(job.source_path))
        except Exception:
            pass
        logger.info("Job COMPLETED %s nzb=%s", job.job_id, nzb_path)

    def _touch_activity(self) -> None:
        self._last_activity_at = time.monotonic()

    def _on_prep_progress(self, state: ProgressState) -> None:
        self._prep_progress = state
        self._touch_activity()
        now = time.monotonic()
        if now - self._last_status_write >= 2.0:
            self._write_status()

    def _on_upload_progress(self, progress: UploadProgress) -> None:
        self._touch_activity()
        now = time.monotonic()
        if now - self._last_status_write >= 2.0:
            self._write_status()

    def _update_health_from_pool(self) -> None:
        healthy, total = self.pool.stats()
        if self.health == HealthState.STOPPING:
            return
        if self.health == HealthState.PAUSED:
            return
        if total == 0 or healthy == 0:
            self.health = HealthState.RECOVERING
        elif healthy < total:
            self.health = HealthState.DEGRADED
        else:
            self.health = HealthState.HEALTHY

    def _watchdog_snapshot(self) -> WatchdogSnapshot:
        healthy, total = self.pool.stats()
        with self._lock:
            active = len(self._active_jobs)
            phase = self._work_phase
        last_article = (
            self.progress.last_success_at if phase == "posting" else None
        )
        return WatchdogSnapshot(
            health=self.health,
            last_activity_at=self._last_activity_at,
            last_article_at=last_article,
            monitor_ok=self.monitor.last_scan_at > 0 or True,
            pool_idle=healthy,
            pool_total=total,
            active_jobs=active,
            phase=phase,
        )

    def _on_stuck(self, snap: WatchdogSnapshot) -> None:
        logger.error(
            "Watchdog recovering (phase=%s); kicking NNTP reconnect",
            snap.phase,
        )
        self.health = HealthState.RECOVERING
        self.pool.kick_reconnect()

    def _status_payload(self) -> dict:
        self._update_health_from_pool()
        healthy, total = self.pool.stats()
        queued = self.db.count_by_states([JobState.QUEUED, JobState.PREPARATION_PAUSED])
        active = self.db.count_by_states(
            [
                JobState.RAR_CREATING,
                JobState.RAR_CREATED,
                JobState.RAR_VALIDATING,
                JobState.RAR_VALID,
                JobState.PAR2_CREATING,
                JobState.PAR2_CREATED,
                JobState.PAR2_VALIDATING,
                JobState.PREPARATION_COMPLETE,
                JobState.PREPARING,
                JobState.ARCHIVED,
                JobState.PAR2,
                JobState.READY_TO_POST,
                JobState.POSTING,
                JobState.POST_PARTIAL,
                JobState.GENERATING_NZB,
            ]
        )
        completed = self.db.count_by_states([JobState.COMPLETED])
        failed = self.db.count_by_states([JobState.FAILED, JobState.ERROR])
        status = RuntimeStatus(
            health=self.health,
            uptime_sec=time.monotonic() - self.started_at,
            jobs_queued=queued,
            jobs_active=active,
            jobs_completed=completed,
            jobs_failed=failed,
            connections_healthy=healthy,
            connections_total=total,
            upload_bytes_per_sec=self.progress.bytes_per_sec,
            current_job_id=self.progress.current_job_id,
            current_article=self.progress.current_article,
            free_disk_bytes=free_disk_bytes(self.settings.tmp_dir),
            last_successful_article_at=self.progress.last_success_at,
            last_error=self._last_error or self.progress.last_error,
            version=self.settings.version,
        )
        prep = self._prep_progress
        current_article = status.current_article
        if prep is not None and prep.percent < 100:
            current_article = prep.format_line()
        return {
            "health": status.health.value,
            "uptime_sec": round(status.uptime_sec, 1),
            "jobs_queued": status.jobs_queued,
            "jobs_active": status.jobs_active,
            "jobs_completed": status.jobs_completed,
            "jobs_failed": status.jobs_failed,
            "connections_healthy": status.connections_healthy,
            "connections_total": status.connections_total,
            "upload_bytes_per_sec": round(status.upload_bytes_per_sec, 1),
            "current_job_id": status.current_job_id,
            "current_article": current_article,
            "prep_percent": None if prep is None else round(prep.percent, 1),
            "prep_eta_sec": None if prep is None or prep.eta_sec is None else int(round(prep.eta_sec)),
            "prep_phase": None if prep is None else prep.phase,
            "free_disk_bytes": status.free_disk_bytes,
            "last_successful_article_at": status.last_successful_article_at,
            "last_error": status.last_error,
            "version": status.version,
        }

    def _write_status(self) -> None:
        """Best-effort status JSON. Never raises — disk-full pauses until space returns."""
        now = time.monotonic()
        # Always advance the throttle so a full disk cannot spam every article.
        self._last_status_write = now
        try:
            payload = self._status_payload()
            text = json.dumps(payload, indent=2)
            with self._status_io_lock:
                atomic_write_text(self.settings.status_path, text, mode=0o600)
            return
        except Exception as exc:
            if is_no_space_error(exc):
                self._disk_exhausted.set()
                self._last_error = "status write failed: no space left on device"
                if now - self._last_status_error_log >= 60.0:
                    self._last_status_error_log = now
                    try:
                        logger.error(
                            "Failed to write status file (disk full); pausing until space frees"
                        )
                    except Exception:
                        pass
                if self._pause_until_disk_free("status write"):
                    try:
                        payload = self._status_payload()
                        text = json.dumps(payload, indent=2)
                        with self._status_io_lock:
                            atomic_write_text(self.settings.status_path, text, mode=0o600)
                    except Exception:
                        pass
                return
            self._last_error = f"status write failed: {exc}"
            if now - self._last_status_error_log >= 60.0:
                self._last_status_error_log = now
                try:
                    logger.exception("Failed to write status file")
                except Exception:
                    pass

    def get_status_text(self) -> str:
        data = self._status_payload()
        return (
            f"PyPostX {data.get('version')}\n"
            f"Bot State: {data.get('health')}\n"
            f"Uptime: {data.get('uptime_sec')}s\n"
            f"Jobs queued: {data.get('jobs_queued')}\n"
            f"Jobs active: {data.get('jobs_active')}\n"
            f"Jobs completed: {data.get('jobs_completed')}\n"
            f"Jobs failed: {data.get('jobs_failed')}\n"
            f"Connections: {data.get('connections_healthy')} / {data.get('connections_total')}\n"
            f"Upload B/s: {data.get('upload_bytes_per_sec')}\n"
            f"Current job: {data.get('current_job_id')}\n"
            f"Current article: {data.get('current_article')}\n"
            f"Free disk: {data.get('free_disk_bytes')}\n"
            f"Last successful article: {data.get('last_successful_article_at')}\n"
            f"Last error: {data.get('last_error')}\n"
        )
