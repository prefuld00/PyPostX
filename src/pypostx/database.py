"""SQLite persistent state store (WAL, foreign keys, transactional updates)."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence

from pypostx.jobs import ArticlePlan, ArticleStatus, Job, JobState
from pypostx.utils import ensure_dir, set_file_mode, utc_now_iso

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    source_path TEXT NOT NULL,
    source_size INTEGER NOT NULL,
    source_mtime REAL NOT NULL,
    source_hash TEXT,
    archive_name TEXT,
    archive_password TEXT,
    workspace TEXT,
    state TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    article_count INTEGER NOT NULL DEFAULT 0,
    successful_article_count INTEGER NOT NULL DEFAULT 0,
    failed_article_count INTEGER NOT NULL DEFAULT 0,
    nzb_path TEXT,
    error TEXT,
    poster_from TEXT,
    groups TEXT NOT NULL DEFAULT '',
    files_json TEXT NOT NULL DEFAULT '[]'
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_source_active
    ON jobs(source_path)
    WHERE state NOT IN ('COMPLETED', 'FAILED', 'QUARANTINED');

CREATE INDEX IF NOT EXISTS idx_jobs_state ON jobs(state);
CREATE INDEX IF NOT EXISTS idx_jobs_archive ON jobs(archive_name);

CREATE TABLE IF NOT EXISTS articles (
    job_id TEXT NOT NULL,
    article_index INTEGER NOT NULL,
    file_name TEXT NOT NULL,
    file_index INTEGER NOT NULL,
    file_count INTEGER NOT NULL,
    part INTEGER NOT NULL,
    part_total INTEGER NOT NULL,
    offset_bytes INTEGER NOT NULL,
    size INTEGER NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0,
    message_id TEXT,
    status TEXT NOT NULL,
    bytes_posted INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (job_id, article_index),
    FOREIGN KEY (job_id) REFERENCES jobs(job_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_articles_status ON articles(job_id, status);

CREATE TABLE IF NOT EXISTS orphans (
    path TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: Path, *, mode: int = 0o600) -> None:
        ensure_dir(path.parent)
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._configure()
        self._migrate()
        set_file_mode(path, mode)

    def _configure(self) -> None:
        cur = self._conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.execute("PRAGMA synchronous=NORMAL")

    def _migrate(self) -> None:
        with self._lock:
            # executescript issues its own COMMIT; do not wrap in BEGIN.
            self._conn.executescript(SCHEMA)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Cursor]:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            try:
                yield cur
                cur.execute("COMMIT")
            except Exception:
                try:
                    cur.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def insert_job(self, job: Job) -> None:
        now = utc_now_iso()
        with self.transaction() as cur:
            cur.execute(
                """
                INSERT INTO jobs (
                    job_id, source_path, source_size, source_mtime, source_hash,
                    archive_name, archive_password, workspace, state, created_at,
                    updated_at, article_count, successful_article_count,
                    failed_article_count, nzb_path, error, poster_from, groups, files_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    job.job_id,
                    job.source_path,
                    job.source_size,
                    job.source_mtime,
                    job.source_hash,
                    job.archive_name,
                    job.archive_password,
                    job.workspace,
                    job.state.value,
                    job.created_at or now,
                    job.updated_at or now,
                    job.article_count,
                    job.successful_article_count,
                    job.failed_article_count,
                    job.nzb_path,
                    job.error,
                    job.poster_from,
                    job.groups,
                    json.dumps(job.files),
                ),
            )

    def update_job(self, job_id: str, **fields: Any) -> None:
        if not fields:
            return
        allowed = {
            "source_path",
            "source_size",
            "source_mtime",
            "source_hash",
            "archive_name",
            "archive_password",
            "workspace",
            "state",
            "article_count",
            "successful_article_count",
            "failed_article_count",
            "nzb_path",
            "error",
            "poster_from",
            "groups",
            "files_json",
        }
        payload: dict[str, Any] = {}
        for key, value in fields.items():
            if key == "state" and isinstance(value, JobState):
                payload["state"] = value.value
            elif key == "files":
                payload["files_json"] = json.dumps(list(value))
            elif key in allowed:
                payload[key] = value
        if not payload:
            return
        payload["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{k}=?" for k in payload)
        values = list(payload.values()) + [job_id]
        with self.transaction() as cur:
            cur.execute(f"UPDATE jobs SET {assignments} WHERE job_id=?", values)

    def get_job(self, job_id: str) -> Job | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        return self._row_to_job(row) if row else None

    def find_active_by_source(self, source_path: str) -> Job | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM jobs
                WHERE source_path=? AND state NOT IN ('COMPLETED','FAILED','QUARANTINED','ERROR')
                ORDER BY created_at DESC LIMIT 1
                """,
                (source_path,),
            ).fetchone()
        return self._row_to_job(row) if row else None

    def find_by_archive_name(self, archive_name: str) -> Job | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM jobs WHERE archive_name=? ORDER BY created_at DESC LIMIT 1",
                (archive_name,),
            ).fetchone()
        return self._row_to_job(row) if row else None

    def list_jobs(self, states: Sequence[JobState] | None = None) -> list[Job]:
        with self._lock:
            if states:
                placeholders = ",".join("?" for _ in states)
                rows = self._conn.execute(
                    f"SELECT * FROM jobs WHERE state IN ({placeholders}) ORDER BY created_at",
                    [s.value for s in states],
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM jobs ORDER BY created_at").fetchall()
        return [self._row_to_job(r) for r in rows]

    def count_by_states(self, states: Sequence[JobState]) -> int:
        if not states:
            return 0
        placeholders = ",".join("?" for _ in states)
        with self._lock:
            row = self._conn.execute(
                f"SELECT COUNT(*) FROM jobs WHERE state IN ({placeholders})",
                [s.value for s in states],
            ).fetchone()
        return int(row[0]) if row else 0

    def _row_to_job(self, row: sqlite3.Row) -> Job:
        files_raw = row["files_json"] if "files_json" in row.keys() else "[]"
        try:
            files = json.loads(files_raw or "[]")
        except json.JSONDecodeError:
            files = []
        return Job(
            job_id=row["job_id"],
            source_path=row["source_path"],
            source_size=row["source_size"],
            source_mtime=row["source_mtime"],
            source_hash=row["source_hash"],
            archive_name=row["archive_name"] or "",
            archive_password=row["archive_password"] or "",
            workspace=row["workspace"] or "",
            state=JobState(row["state"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            article_count=row["article_count"],
            successful_article_count=row["successful_article_count"],
            failed_article_count=row["failed_article_count"],
            nzb_path=row["nzb_path"],
            error=row["error"],
            poster_from=row["poster_from"],
            groups=row["groups"] or "",
            files=list(files),
        )

    def replace_article_plan(self, job_id: str, plans: Sequence[ArticlePlan]) -> None:
        now = utc_now_iso()
        with self.transaction() as cur:
            cur.execute("DELETE FROM articles WHERE job_id=?", (job_id,))
            cur.executemany(
                """
                INSERT INTO articles (
                    job_id, article_index, file_name, file_index, file_count,
                    part, part_total, offset_bytes, size, attempt, message_id,
                    status, bytes_posted, last_error, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                [
                    (
                        p.job_id,
                        p.article_index,
                        p.file_name,
                        p.file_index,
                        p.file_count,
                        p.part,
                        p.part_total,
                        p.offset,
                        p.size,
                        p.attempt,
                        p.message_id,
                        p.status.value,
                        p.bytes_posted,
                        p.last_error,
                        now,
                    )
                    for p in plans
                ],
            )
            cur.execute(
                "UPDATE jobs SET article_count=?, updated_at=? WHERE job_id=?",
                (len(plans), now, job_id),
            )

    def update_article(self, job_id: str, article_index: int, **fields: Any) -> None:
        allowed = {
            "attempt",
            "message_id",
            "status",
            "bytes_posted",
            "last_error",
            "file_name",
        }
        payload: dict[str, Any] = {}
        for key, value in fields.items():
            if key == "status" and isinstance(value, ArticleStatus):
                payload["status"] = value.value
            elif key in allowed:
                payload[key] = value
        if not payload:
            return
        payload["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{k}=?" for k in payload)
        values = list(payload.values()) + [job_id, article_index]
        with self.transaction() as cur:
            cur.execute(
                f"UPDATE articles SET {assignments} WHERE job_id=? AND article_index=?",
                values,
            )

    def list_articles(self, job_id: str) -> list[ArticlePlan]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM articles WHERE job_id=? ORDER BY article_index",
                (job_id,),
            ).fetchall()
        return [self._row_to_article(r) for r in rows]

    def list_pending_articles(self, job_id: str) -> list[ArticlePlan]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM articles
                WHERE job_id=? AND status != 'SUCCESS'
                ORDER BY article_index
                """,
                (job_id,),
            ).fetchall()
        return [self._row_to_article(r) for r in rows]

    def list_successful_articles(self, job_id: str) -> list[ArticlePlan]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM articles
                WHERE job_id=? AND status='SUCCESS' AND message_id IS NOT NULL AND message_id != ''
                ORDER BY file_index, part
                """,
                (job_id,),
            ).fetchall()
        return [self._row_to_article(r) for r in rows]

    def refresh_job_article_counts(self, job_id: str) -> None:
        with self.transaction() as cur:
            cur.execute(
                """
                UPDATE jobs SET
                    article_count=(SELECT COUNT(*) FROM articles WHERE job_id=?),
                    successful_article_count=(SELECT COUNT(*) FROM articles WHERE job_id=? AND status='SUCCESS'),
                    failed_article_count=(SELECT COUNT(*) FROM articles WHERE job_id=? AND status='FAILED'),
                    updated_at=?
                WHERE job_id=?
                """,
                (job_id, job_id, job_id, utc_now_iso(), job_id),
            )

    def _row_to_article(self, row: sqlite3.Row) -> ArticlePlan:
        return ArticlePlan(
            job_id=row["job_id"],
            article_index=row["article_index"],
            file_name=row["file_name"],
            file_index=row["file_index"],
            file_count=row["file_count"],
            part=row["part"],
            part_total=row["part_total"],
            offset=row["offset_bytes"],
            size=row["size"],
            attempt=row["attempt"],
            message_id=row["message_id"],
            status=ArticleStatus(row["status"]),
            last_error=row["last_error"],
            bytes_posted=row["bytes_posted"],
        )

    def mark_orphan(self, path: str, kind: str, note: str | None = None) -> None:
        with self.transaction() as cur:
            cur.execute(
                """
                INSERT INTO orphans(path, kind, note, created_at)
                VALUES (?,?,?,?)
                ON CONFLICT(path) DO UPDATE SET kind=excluded.kind, note=excluded.note
                """,
                (path, kind, note, utc_now_iso()),
            )

    def list_orphans(self) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute("SELECT * FROM orphans ORDER BY created_at").fetchall())

    def set_meta(self, key: str, value: str) -> None:
        with self.transaction() as cur:
            cur.execute(
                "INSERT INTO meta(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def get_meta(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return str(row[0]) if row else None

    def files_list(self, job_id: str) -> list[str]:
        job = self.get_job(job_id)
        return list(job.files) if job else []

    def set_files_list(self, job_id: str, files: Sequence[str]) -> None:
        self.update_job(job_id, files=list(files))
