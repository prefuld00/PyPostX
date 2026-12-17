"""NNTP STAT post-check: confirm Message-IDs exist before NZB / workspace cleanup.

Inspired by Nyuu's post-check: after POST 240, ``STAT <Message-ID>`` must return
223. A 430 means the article is missing — mark PENDING and repost with a new
Message-ID. This is a presence check only (not body integrity).
"""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from pypostx.config import Settings
from pypostx.connections import ConnectionPool
from pypostx.database import Database
from pypostx.jobs import ArticlePlan, ArticleStatus, Job
from pypostx.nntp import NntpConnection, NntpError, NntpProtocolError
from pypostx.utils import scrub_secrets

logger = logging.getLogger("pypostx.post_check")


@dataclass(frozen=True)
class StatOutcome:
    article_index: int
    message_id: str
    present: bool
    error: str | None = None


def _stat_once(conn: NntpConnection, message_id: str) -> tuple[bool, str | None]:
    """Return (present, error). error set on unexpected failure."""
    resp = conn.stat_article(message_id)
    if resp.code == 223:
        return True, None
    if resp.code == 430:
        return False, None
    return False, f"STAT unexpected {resp.code}: {resp.text}"


def stat_message_id(
    pool: ConnectionPool,
    message_id: str,
    *,
    settings: Settings,
    secrets: list[str],
) -> tuple[bool, str | None]:
    """STAT with connection-level retries. Returns (present, error)."""
    last_err = "unknown"
    for attempt in range(1, settings.post_check_stat_retries + 1):
        conn = None
        failed = False
        try:
            conn = pool.acquire(
                timeout=settings.reconnect_max_sec + settings.nntp_timeout_sec + 30
            )
            present, err = _stat_once(conn, message_id)
            if err is None:
                return present, None
            last_err = scrub_secrets(err, secrets)
            failed = True
        except (NntpError, NntpProtocolError, OSError, TimeoutError) as exc:
            failed = True
            last_err = scrub_secrets(str(exc), secrets)
        except Exception as exc:
            failed = True
            last_err = scrub_secrets(str(exc), secrets)
        finally:
            if conn is not None:
                pool.release(conn, failed=failed)
        if attempt < settings.post_check_stat_retries:
            time.sleep(min(0.5 * attempt, 3.0))
    return False, last_err


def find_missing_articles(
    *,
    articles: list[ArticlePlan],
    pool: ConnectionPool,
    settings: Settings,
    secrets: list[str],
) -> tuple[list[ArticlePlan], list[str]]:
    """STAT all SUCCESS articles. Return (missing articles, hard errors)."""
    targets = [
        a
        for a in articles
        if a.status == ArticleStatus.SUCCESS and a.message_id
    ]
    if not targets:
        return [], ["no SUCCESS articles with Message-ID to verify"]

    missing: list[ArticlePlan] = []
    errors: list[str] = []
    lock = threading.Lock()
    workers = max(1, min(settings.threads, len(targets), settings.connections))

    def _one(art: ArticlePlan) -> StatOutcome:
        assert art.message_id is not None
        present, err = stat_message_id(
            pool, art.message_id, settings=settings, secrets=secrets
        )
        return StatOutcome(
            article_index=art.article_index,
            message_id=art.message_id,
            present=present,
            error=err,
        )

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="stat") as ex:
        futures = {ex.submit(_one, art): art for art in targets}
        for fut in as_completed(futures):
            art = futures[fut]
            try:
                outcome = fut.result()
            except Exception as exc:
                with lock:
                    errors.append(
                        scrub_secrets(
                            f"article {art.article_index}: {exc}",
                            secrets,
                        )
                    )
                continue
            if outcome.error:
                with lock:
                    errors.append(
                        f"article {outcome.article_index} mid={outcome.message_id}: "
                        f"{outcome.error}"
                    )
            elif not outcome.present:
                with lock:
                    missing.append(art)

    missing.sort(key=lambda a: a.article_index)
    return missing, errors


def mark_missing_for_repost(db: Database, missing: list[ArticlePlan]) -> None:
    """Clear SUCCESS so upload_job will rebuild with a new Message-ID."""
    for art in missing:
        db.update_article(
            art.job_id,
            art.article_index,
            status=ArticleStatus.PENDING,
            message_id=None,
            bytes_posted=0,
            last_error="STAT 430: article missing; will repost with new Message-ID",
        )
    if missing:
        db.refresh_job_article_counts(missing[0].job_id)


def verify_and_repair(
    *,
    settings: Settings,
    db: Database,
    pool: ConnectionPool,
    job: Job,
    workspace: Path,
    upload_fn,
    secrets: list[str] | None = None,
) -> bool:
    """STAT all SUCCESS articles; repost missing until present or rounds exhausted.

    ``upload_fn`` is typically ``ArticleUploader.upload_job`` bound for this job.
    Returns True only when every SUCCESS Message-ID is present on the server.
    Does not delete workspace or originals — caller does that after NZB.
    """
    if not settings.post_check:
        return True

    sec = list(secrets or [])
    if settings.post_check_delay_sec > 0:
        time.sleep(settings.post_check_delay_sec)

    for round_i in range(1, settings.post_check_rounds + 1):
        articles = db.list_articles(job.job_id)
        missing, errors = find_missing_articles(
            articles=articles,
            pool=pool,
            settings=settings,
            secrets=sec,
        )
        if errors:
            logger.error(
                "Post-check STAT errors for job %s (round %s/%s): %s",
                job.job_id,
                round_i,
                settings.post_check_rounds,
                "; ".join(errors[:5]),
            )
            return False
        if not missing:
            logger.info(
                "Post-check OK for job %s (%s articles present after STAT)",
                job.job_id,
                sum(
                    1
                    for a in articles
                    if a.status == ArticleStatus.SUCCESS and a.message_id
                ),
            )
            return True

        logger.warning(
            "Post-check: job %s missing %s/%s article(s) on server "
            "(round %s/%s) — reposting with new Message-IDs",
            job.job_id,
            len(missing),
            sum(1 for a in articles if a.status == ArticleStatus.SUCCESS),
            round_i,
            settings.post_check_rounds,
        )
        mark_missing_for_repost(db, missing)
        try:
            pool.preflight()
        except Exception as exc:
            logger.warning(
                "Pool preflight before post-check repost: %s",
                scrub_secrets(str(exc), sec),
            )
        if not upload_fn(job, workspace):
            logger.error(
                "Post-check repost incomplete for job %s after missing STAT",
                job.job_id,
            )
            return False

    # Final STAT pass after last repost round
    articles = db.list_articles(job.job_id)
    missing, errors = find_missing_articles(
        articles=articles,
        pool=pool,
        settings=settings,
        secrets=sec,
    )
    if errors:
        logger.error(
            "Post-check final STAT errors for job %s: %s",
            job.job_id,
            "; ".join(errors[:5]),
        )
        return False
    if missing:
        logger.error(
            "Post-check failed for job %s: %s article(s) still missing after %s rounds",
            job.job_id,
            len(missing),
            settings.post_check_rounds,
        )
        return False
    logger.info("Post-check OK for job %s after final STAT", job.job_id)
    return True
