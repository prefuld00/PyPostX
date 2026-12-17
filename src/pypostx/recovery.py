"""Crash / reboot recovery: resume jobs from SQLite + workspace artifacts."""

from __future__ import annotations

import logging
from pathlib import Path

from pypostx.database import Database
from pypostx.jobs import (
    ArticleStatus,
    Job,
    JobState,
    PAR2_IN_PROGRESS_STATES,
    PREP_COMPLETE_STATES,
    RAR_IN_PROGRESS_STATES,
    RAR_VALID_STATES,
    RECOVERABLE_STATES,
    UPLOAD_STATES,
)
from pypostx.workspace import WorkspaceManager

logger = logging.getLogger("pypostx.recovery")


def infer_resume_state(
    job: Job,
    ws: WorkspaceManager,
    *,
    par2_required: bool = True,
) -> JobState:
    """Determine the earliest safe step to resume for a job."""
    if job.state in {JobState.COMPLETED, JobState.FAILED, JobState.QUARANTINED, JobState.ERROR}:
        return job.state

    if job.state in {JobState.SFV_PREFLIGHT, JobState.SFV_VALID}:
        # Re-run the gate from QUEUED; never skip to RAR after a partial SFV step.
        return JobState.QUEUED

    if job.state in {JobState.SFV_FAILED, JobState.MOVING_TO_ERROR}:
        # Source may already be in error_path; do not start RAR.
        try:
            if Path(job.source_path).exists():
                return JobState.QUEUED
        except OSError:
            pass
        return JobState.ERROR

    payload_ok = False
    par2_ok = False
    files: list = []
    try:
        if job.archive_name:
            ws.bind_existing(job.archive_name)
            payload_ok = ws.has_payload(job.archive_name)
            par2_ok = ws.has_par2(job.archive_name)
            files = ws.list_upload_files(job.archive_name)
    except Exception:
        payload_ok = False

    par2_ready = (not par2_required) or par2_ok

    if job.state == JobState.POST_VERIFYING:
        if payload_ok and par2_ready and files:
            return JobState.POST_VERIFYING
        if payload_ok:
            return JobState.RAR_VALID
        return JobState.QUEUED

    if job.state in UPLOAD_STATES - PREP_COMPLETE_STATES:
        if payload_ok and par2_ready and files:
            return JobState.PREPARATION_COMPLETE
        if payload_ok:
            return JobState.RAR_VALID
        return JobState.QUEUED

    if job.state in PREP_COMPLETE_STATES:
        if payload_ok and par2_ready:
            return JobState.PREPARATION_COMPLETE
        if payload_ok:
            return JobState.RAR_VALID
        return JobState.QUEUED

    if job.state in PAR2_IN_PROGRESS_STATES | RAR_VALID_STATES:
        if payload_ok and par2_ready:
            return JobState.PAR2_CREATED if par2_required else JobState.RAR_VALID
        if payload_ok:
            return JobState.RAR_VALID
        return JobState.QUEUED

    if job.state in RAR_IN_PROGRESS_STATES:
        if payload_ok:
            return JobState.RAR_VALID
        return JobState.QUEUED

    return JobState.QUEUED


def _nzb_missing(job: Job) -> bool:
    if not job.nzb_path:
        return True
    try:
        return not Path(job.nzb_path).is_file()
    except OSError:
        return True


def recover_jobs(
    db: Database,
    ws: WorkspaceManager,
    *,
    par2_required: bool = True,
) -> list[Job]:
    jobs = db.list_jobs(list(RECOVERABLE_STATES))
    recovered: list[Job] = []
    for job in db.list_jobs([JobState.FAILED]):
        articles = db.list_articles(job.job_id)
        pending = [a for a in articles if a.status != ArticleStatus.SUCCESS]
        successes = [
            a
            for a in articles
            if a.status == ArticleStatus.SUCCESS and a.message_id
        ]
        if (
            not pending
            and successes
            and _nzb_missing(job)
            and job.archive_name
            and ws.has_payload(job.archive_name)
            and ((not par2_required) or ws.has_par2(job.archive_name))
        ):
            # Upload finished; NZB finalize crashed — resume finalize only.
            logger.info(
                "Recovery: FAILED job %s has all articles SUCCESS but NZB missing; resume NZB",
                job.job_id,
            )
            db.update_job(job.job_id, state=JobState.GENERATING_NZB, error=None)
            job.state = JobState.GENERATING_NZB
            recovered.append(job)
            continue
        if not pending and successes and not _nzb_missing(job):
            # NZB already on disk but state was wrongly rolled back to FAILED.
            logger.info(
                "Recovery: FAILED job %s has SUCCESS articles and NZB present; mark COMPLETED",
                job.job_id,
            )
            db.update_job(
                job.job_id,
                state=JobState.COMPLETED,
                nzb_path=job.nzb_path,
                error=None,
            )
            job.state = JobState.COMPLETED
            recovered.append(job)
            continue
        if pending and job.archive_name and ws.has_payload(job.archive_name):
            if par2_required and not ws.has_par2(job.archive_name):
                logger.info(
                    "Recovery: FAILED job %s has RAR but PAR2 missing; resume PAR2",
                    job.job_id,
                )
                db.update_job(job.job_id, state=JobState.RAR_VALID, error=None)
                job.state = JobState.RAR_VALID
            else:
                logger.info(
                    "Recovery: resuming FAILED incomplete job %s (%s article(s) left)",
                    job.job_id,
                    len(pending),
                )
                db.update_job(job.job_id, state=JobState.PREPARATION_COMPLETE, error=None)
                job.state = JobState.PREPARATION_COMPLETE
            recovered.append(job)
    for job in jobs:
        target = infer_resume_state(job, ws, par2_required=par2_required)
        if target != job.state:
            logger.info("Recovery: job %s %s -> %s", job.job_id, job.state.value, target.value)
            db.update_job(job.job_id, state=target, error=None)
            job.state = target
        recovered.append(job)
    ws.scan_orphans(db.list_jobs())
    return recovered
