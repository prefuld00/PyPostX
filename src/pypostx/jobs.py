"""Job state machine and article models."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class JobState(str, Enum):
    DISCOVERED = "DISCOVERED"
    WAITING_STABILITY = "WAITING_STABILITY"
    QUEUED = "QUEUED"
    SFV_PREFLIGHT = "SFV_PREFLIGHT"
    SFV_VALID = "SFV_VALID"
    SFV_FAILED = "SFV_FAILED"
    MOVING_TO_ERROR = "MOVING_TO_ERROR"
    ERROR = "ERROR"
    RAR_CREATING = "RAR_CREATING"
    RAR_CREATED = "RAR_CREATED"
    RAR_VALIDATING = "RAR_VALIDATING"
    RAR_VALID = "RAR_VALID"
    PAR2_CREATING = "PAR2_CREATING"
    PAR2_CREATED = "PAR2_CREATED"
    PAR2_VALIDATING = "PAR2_VALIDATING"
    PREPARATION_COMPLETE = "PREPARATION_COMPLETE"
    # Legacy names still present in SQLite from earlier releases
    PREPARING = "PREPARING"
    ARCHIVED = "ARCHIVED"
    PAR2 = "PAR2"
    READY_TO_POST = "READY_TO_POST"
    POSTING = "POSTING"
    POST_PARTIAL = "POST_PARTIAL"
    POST_VERIFYING = "POST_VERIFYING"
    GENERATING_NZB = "GENERATING_NZB"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    ORPHANED = "ORPHANED"
    QUARANTINED = "QUARANTINED"
    PREPARATION_PAUSED = "PREPARATION_PAUSED"


class ArticleStatus(str, Enum):
    PENDING = "PENDING"
    POSTING = "POSTING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"


class HealthState(str, Enum):
    STARTING = "STARTING"
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    RECOVERING = "RECOVERING"
    PAUSED = "PAUSED"
    STOPPING = "STOPPING"


TERMINAL_STATES: frozenset[JobState] = frozenset(
    {
        JobState.COMPLETED,
        JobState.FAILED,
        JobState.QUARANTINED,
        JobState.ERROR,
    }
)

RECOVERABLE_STATES: frozenset[JobState] = frozenset(
    {
        JobState.DISCOVERED,
        JobState.WAITING_STABILITY,
        JobState.QUEUED,
        JobState.SFV_PREFLIGHT,
        JobState.SFV_VALID,
        JobState.SFV_FAILED,
        JobState.MOVING_TO_ERROR,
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
        JobState.POST_VERIFYING,
        JobState.GENERATING_NZB,
        JobState.PREPARATION_PAUSED,
        JobState.ORPHANED,
    }
)

RAR_IN_PROGRESS_STATES: frozenset[JobState] = frozenset(
    {
        JobState.QUEUED,
        JobState.SFV_PREFLIGHT,
        JobState.SFV_VALID,
        JobState.PREPARATION_PAUSED,
        JobState.PREPARING,
        JobState.RAR_CREATING,
        JobState.RAR_CREATED,
        JobState.RAR_VALIDATING,
    }
)

RAR_VALID_STATES: frozenset[JobState] = frozenset({JobState.RAR_VALID, JobState.ARCHIVED})

PAR2_IN_PROGRESS_STATES: frozenset[JobState] = frozenset(
    {
        JobState.PAR2_CREATING,
        JobState.PAR2_CREATED,
        JobState.PAR2_VALIDATING,
        JobState.PAR2,
    }
)

PREP_COMPLETE_STATES: frozenset[JobState] = frozenset(
    {JobState.PREPARATION_COMPLETE, JobState.READY_TO_POST}
)

UPLOAD_STATES: frozenset[JobState] = frozenset(
    {
        JobState.PREPARATION_COMPLETE,
        JobState.READY_TO_POST,
        JobState.POSTING,
        JobState.POST_PARTIAL,
        JobState.POST_VERIFYING,
        JobState.GENERATING_NZB,
    }
)


@dataclass
class ArticlePlan:
    job_id: str
    article_index: int
    file_name: str
    file_index: int
    file_count: int
    part: int
    part_total: int
    offset: int
    size: int
    attempt: int = 0
    message_id: str | None = None
    status: ArticleStatus = ArticleStatus.PENDING
    last_error: str | None = None
    bytes_posted: int = 0


@dataclass
class Job:
    job_id: str
    source_path: str
    source_size: int
    source_mtime: float
    source_hash: str | None
    archive_name: str
    archive_password: str
    workspace: str
    state: JobState
    created_at: str
    updated_at: str
    article_count: int = 0
    successful_article_count: int = 0
    failed_article_count: int = 0
    nzb_path: str | None = None
    error: str | None = None
    poster_from: str | None = None
    groups: str = ""
    files: list[str] = field(default_factory=list)

    @property
    def workspace_path(self) -> Path:
        return Path(self.workspace)

    @property
    def source(self) -> Path:
        return Path(self.source_path)

    def extra(self) -> dict[str, Any]:
        return {
            "poster_from": self.poster_from,
            "files": list(self.files),
        }


@dataclass
class RuntimeStatus:
    health: HealthState = HealthState.STARTING
    uptime_sec: float = 0.0
    jobs_queued: int = 0
    jobs_active: int = 0
    jobs_completed: int = 0
    jobs_failed: int = 0
    connections_healthy: int = 0
    connections_total: int = 0
    upload_bytes_per_sec: float = 0.0
    current_job_id: str | None = None
    current_article: str | None = None
    free_disk_bytes: int = 0
    last_successful_article_at: float | None = None
    last_error: str | None = None
    version: str = ""
