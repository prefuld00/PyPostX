"""Tests for NNTP STAT post-check and missing-article repost."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
import ssl

from pypostx.article import plan_job_articles
from pypostx.config import Settings
from pypostx.connections import ConnectionPool
from pypostx.database import Database
from pypostx.jobs import ArticleStatus, Job, JobState
from pypostx.nntp import NntpConnection
from pypostx.post_check import verify_and_repair
from pypostx.uploader import ArticleUploader
from pypostx.utils import random_archive_name, random_archive_password, utc_now_iso
from tests.fake_nntp import FakeNntpServer, generate_self_signed_cert


def _ssl_ctx() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _settings(tmp_path: Path, port: int) -> Settings:
    base = Settings().with_work_dir(tmp_path)
    return replace(
        base,
        monitor_dir=tmp_path / "upload",
        output_dir=tmp_path / "nzb2",
        nntp_host="127.0.0.1",
        nntp_port=port,
        nntp_user="testuser",
        nntp_pass="testpass",
        connections=4,
        threads=2,
        retry=5,
        nntp_ssl=True,
        nntp_timeout_sec=10.0,
        reconnect_initial_sec=0.2,
        reconnect_max_sec=2.0,
        reconnect_jitter_sec=0.0,
        post_check=True,
        post_check_rounds=3,
        post_check_delay_sec=0.0,
        post_check_stat_retries=2,
        article_size=64,
        min_free_bytes=1,
        disk_space_multiplier=1.0,
        sfv_preflight_check=False,
    )


def _job(tmp_path: Path, archive: str, password: str, source: Path, ws: Path) -> Job:
    now = utc_now_iso()
    return Job(
        job_id="job-stat-1",
        source_path=str(source),
        source_size=source.stat().st_size,
        source_mtime=source.stat().st_mtime,
        source_hash=None,
        archive_name=archive,
        archive_password=password,
        workspace=str(ws),
        state=JobState.PREPARATION_COMPLETE,
        created_at=now,
        updated_at=now,
        poster_from="poster@PyPostX",
        groups="alt.binaries.test",
    )


@pytest.mark.integration
def test_stat_present_and_missing(tmp_path: Path) -> None:
    cert, key = generate_self_signed_cert(tmp_path / "certs")
    srv = FakeNntpServer(certfile=cert, keyfile=key)
    srv.start()
    try:
        conn = NntpConnection(
            conn_id=1,
            host="127.0.0.1",
            port=srv.bound_port,
            username="testuser",
            password="testpass",
            ssl_context=_ssl_ctx(),
        )
        conn.connect()
        article = (
            b"From: a@PyPostX\r\n"
            b"Newsgroups: alt.binaries.test\r\n"
            b"Subject: abc\r\n"
            b"Message-ID: <mid-stat@PyPostX>\r\n"
            b"\r\n"
            b"body\r\n"
            b".\r\n"
        )
        assert conn.post_article(article).code == 240
        ok = conn.stat_article("mid-stat@PyPostX")
        assert ok.code == 223
        missing = conn.stat_article("<gone@PyPostX>")
        assert missing.code == 430
        conn.close()
    finally:
        srv.stop()


@pytest.mark.integration
def test_post_check_reposts_swallowed_articles(tmp_path: Path) -> None:
    """POST 240 without storing → STAT 430 → repost with new Message-ID → OK."""
    cert, key = generate_self_signed_cert(tmp_path / "certs")
    # First posted article is accepted but not stored (ghost 240).
    srv = FakeNntpServer(certfile=cert, keyfile=key, swallow_article_numbers={1})
    srv.start()
    try:
        settings = _settings(tmp_path, srv.bound_port)
        settings.monitor_dir.mkdir(parents=True)
        settings.output_dir.mkdir(parents=True)
        source = settings.monitor_dir / "payload.bin"
        # Enough bytes for multiple articles so swallow hits only the first.
        source.write_bytes(b"ABCDEFGH" * 20)

        archive = random_archive_name()
        password = random_archive_password()
        ws = settings.tmp_dir / archive
        ws.mkdir(parents=True)
        payload = ws / "payload.bin"
        payload.write_bytes(source.read_bytes())

        db = Database(settings.db_path)
        job = _job(tmp_path, archive, password, source, ws)
        job.files = [payload.name]
        db.insert_job(job)
        plans = plan_job_articles(
            job_id=job.job_id,
            files=[payload],
            article_size=settings.article_size,
        )
        assert len(plans) >= 2
        db.replace_article_plan(job.job_id, plans)

        pool = ConnectionPool(settings, ssl_context=_ssl_ctx())
        pool.start()
        uploader = ArticleUploader(settings=settings, db=db, pool=pool)
        assert uploader.upload_job(job, ws)

        first_ids = {
            a.message_id
            for a in db.list_successful_articles(job.job_id)
            if a.message_id
        }
        assert first_ids
        # One SUCCESS Message-ID is not on the server (swallowed).
        stored = {a.message_id for a in srv.articles}
        assert first_ids - stored

        ok = verify_and_repair(
            settings=settings,
            db=db,
            pool=pool,
            job=job,
            workspace=ws,
            upload_fn=uploader.upload_job,
            secrets=[settings.nntp_pass, password],
        )
        assert ok is True

        final = db.list_successful_articles(job.job_id)
        assert len(final) == len(plans)
        assert all(a.status == ArticleStatus.SUCCESS and a.message_id for a in final)
        final_ids = {a.message_id for a in final}
        stored_after = {a.message_id for a in srv.articles}
        assert final_ids <= stored_after
        # Repost used at least one new Message-ID.
        assert final_ids != first_ids or len(stored_after) >= len(plans)

        pool.close()
        db.close()
    finally:
        srv.stop()


@pytest.mark.integration
def test_post_check_all_present_no_repost(tmp_path: Path) -> None:
    cert, key = generate_self_signed_cert(tmp_path / "certs")
    srv = FakeNntpServer(certfile=cert, keyfile=key)
    srv.start()
    try:
        settings = _settings(tmp_path, srv.bound_port)
        settings.monitor_dir.mkdir(parents=True)
        source = settings.monitor_dir / "small.bin"
        source.write_bytes(b"hello-post-check")
        archive = random_archive_name()
        password = random_archive_password()
        ws = settings.tmp_dir / archive
        ws.mkdir(parents=True)
        payload = ws / "small.bin"
        payload.write_bytes(source.read_bytes())

        db = Database(settings.db_path)
        job = _job(tmp_path, archive, password, source, ws)
        job.files = [payload.name]
        db.insert_job(job)
        plans = plan_job_articles(
            job_id=job.job_id, files=[payload], article_size=settings.article_size
        )
        db.replace_article_plan(job.job_id, plans)

        pool = ConnectionPool(settings, ssl_context=_ssl_ctx())
        pool.start()
        uploader = ArticleUploader(settings=settings, db=db, pool=pool)
        assert uploader.upload_job(job, ws)
        before = [a.message_id for a in db.list_successful_articles(job.job_id)]
        posts_before = len(srv.articles)

        assert verify_and_repair(
            settings=settings,
            db=db,
            pool=pool,
            job=job,
            workspace=ws,
            upload_fn=uploader.upload_job,
            secrets=[settings.nntp_pass],
        )
        after = [a.message_id for a in db.list_successful_articles(job.job_id)]
        assert after == before
        assert len(srv.articles) == posts_before
        pool.close()
        db.close()
    finally:
        srv.stop()
