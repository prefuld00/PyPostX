"""Crash recovery and end-to-end restore tests."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path

import pytest
import ssl

from pypostx.article import plan_job_articles
from pypostx.config import Settings
from pypostx.connections import ConnectionPool
from pypostx.database import Database
from pypostx.jobs import ArticleStatus, Job, JobState
from pypostx.nzb import build_nzb_xml, parse_nzb_message_ids, write_nzb_atomic
from pypostx.par2 import generate_par2
from pypostx.rar import create_encrypted_rar, extract_rar
from pypostx.recovery import infer_resume_state, recover_jobs
from pypostx.uploader import ArticleUploader
from pypostx.utils import random_archive_name, random_archive_password, random_from_header, utc_now_iso
from pypostx.workspace import WorkspaceManager
from pypostx.yenc import yenc_decode_body
from tests.fake_nntp import FakeNntpServer, generate_self_signed_cert


def _settings(tmp_path: Path, port: int, user: str = "testuser", password: str = "testpass", connections: int = 4) -> Settings:
    base = Settings().with_work_dir(tmp_path)
    return replace(
        base,
        monitor_dir=tmp_path / "upload",
        output_dir=tmp_path / "nzb2",
        nntp_host="127.0.0.1",
        nntp_port=port,
        nntp_user=user,
        nntp_pass=password,
        connections=connections,
        threads=2,
        retry=5,
        nntp_ssl=True,
        nntp_timeout_sec=10.0,
        reconnect_initial_sec=0.2,
        reconnect_max_sec=2.0,
        reconnect_jitter_sec=0.0,
        min_free_bytes=1,
        disk_space_multiplier=1.0,
    )


def _ssl_ctx() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _job(tmp_path: Path, archive: str, password: str, source: Path, ws: Path) -> Job:
    now = utc_now_iso()
    return Job(
        job_id="job-1",
        source_path=str(source),
        source_size=source.stat().st_size,
        source_mtime=source.stat().st_mtime,
        source_hash=None,
        archive_name=archive,
        archive_password=password,
        workspace=str(ws),
        state=JobState.QUEUED,
        created_at=now,
        updated_at=now,
        poster_from=random_from_header(),
        groups="alt.binaries.test,alt.binaries.misc",
    )


def test_recovery_after_rar_crash(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    ws = WorkspaceManager(tmp_path / "usenet_tmp", db)
    archive = random_archive_name()
    source = tmp_path / "upload" / "x.bin"
    source.parent.mkdir()
    source.write_bytes(b"hello-rar")
    job = _job(tmp_path, archive, random_archive_password(), source, ws.path_for(archive))
    job.state = JobState.PREPARING
    db.insert_job(job)
    resumed = infer_resume_state(job, ws)
    assert resumed == JobState.QUEUED
    db.close()


def test_recovery_after_par2_partial(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    wsman = WorkspaceManager(tmp_path / "usenet_tmp", db)
    archive = random_archive_name()
    password = random_archive_password()
    source = tmp_path / "src.bin"
    source.write_bytes(b"par2-partial-source-data" * 100)
    settings = Settings().with_work_dir(tmp_path)
    path = wsman.create(archive)
    create_encrypted_rar(
        settings=settings, workspace=path, archive_name=archive, source=source, password=password
    )
    (path / f"{archive}.par2").write_bytes(b"")
    (path / f"{archive}.vol00+01.par2").write_bytes(b"partial")
    job = _job(tmp_path, archive, password, source, path)
    job.state = JobState.PAR2
    db.insert_job(job)
    resumed = infer_resume_state(job, wsman)
    assert resumed == JobState.RAR_VALID
    generate_par2(settings=settings, workspace=path, archive_name=archive)
    assert wsman.has_par2(archive)
    db.close()


def test_recovery_mid_upload(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    ws = WorkspaceManager(tmp_path / "usenet_tmp", db)
    archive = random_archive_name()
    path = ws.create(archive)
    (path / f"{archive}.rar").write_bytes(b"RAR")
    (path / f"{archive}.par2").write_bytes(b"PAR")
    source = tmp_path / "s.bin"
    source.write_bytes(b"x")
    job = _job(tmp_path, archive, "pw", source, path)
    job.state = JobState.POSTING
    db.insert_job(job)
    assert infer_resume_state(job, ws) == JobState.PREPARATION_COMPLETE
    db.close()


def test_recovery_without_rar_payload(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    ws = WorkspaceManager(tmp_path / "usenet_tmp", db)
    archive = "clip"
    path = ws.create(archive)
    (path / "clip.mkv").write_bytes(b"video")
    (path / "clip.par2").write_bytes(b"PAR")
    source = tmp_path / "clip.mkv"
    source.write_bytes(b"video")
    job = _job(tmp_path, archive, "", source, path)
    job.state = JobState.POSTING
    db.insert_job(job)
    assert infer_resume_state(job, ws) == JobState.PREPARATION_COMPLETE
    db.close()


def test_recovery_failed_incomplete_upload(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    ws = WorkspaceManager(tmp_path / "usenet_tmp", db)
    archive = random_archive_name()
    path = ws.create(archive)
    (path / f"{archive}.rar").write_bytes(b"RAR")
    (path / f"{archive}.par2").write_bytes(b"PAR")
    source = tmp_path / "s.bin"
    source.write_bytes(b"x")
    job = _job(tmp_path, archive, "pw", source, path)
    job.state = JobState.FAILED
    db.insert_job(job)
    from pypostx.jobs import ArticlePlan

    db.replace_article_plan(
        job.job_id,
        [
            ArticlePlan(
                job_id=job.job_id,
                article_index=1,
                file_name=f"{archive}.rar",
                file_index=1,
                file_count=1,
                part=1,
                part_total=1,
                offset=0,
                size=3,
                status=ArticleStatus.FAILED,
            )
        ],
    )
    recovered = recover_jobs(db, ws)
    assert any(j.job_id == job.job_id and j.state == JobState.PREPARATION_COMPLETE for j in recovered)
    db.close()


def test_recovery_failed_all_success_missing_nzb(tmp_path: Path) -> None:
    """Upload finished but NZB finalize crashed → resume GENERATING_NZB."""
    db = Database(tmp_path / "db.sqlite3")
    ws = WorkspaceManager(tmp_path / "usenet_tmp", db)
    archive = random_archive_name()
    path = ws.create(archive)
    (path / f"{archive}.rar").write_bytes(b"RARDATA")
    (path / f"{archive}.par2").write_bytes(b"PAR")
    source = tmp_path / "s.bin"
    source.write_bytes(b"x")
    job = _job(tmp_path, archive, "pw", source, path)
    job.state = JobState.FAILED
    job.nzb_path = None
    db.insert_job(job)
    from pypostx.jobs import ArticlePlan

    db.replace_article_plan(
        job.job_id,
        [
            ArticlePlan(
                job_id=job.job_id,
                article_index=1,
                file_name=f"{archive}.rar",
                file_index=1,
                file_count=1,
                part=1,
                part_total=1,
                offset=0,
                size=7,
                status=ArticleStatus.SUCCESS,
                message_id="abc@PyPostX",
            )
        ],
    )
    recovered = recover_jobs(db, ws)
    assert any(j.job_id == job.job_id and j.state == JobState.GENERATING_NZB for j in recovered)
    db.close()


def test_recovery_failed_with_existing_nzb_marks_completed(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    ws = WorkspaceManager(tmp_path / "usenet_tmp", db)
    archive = random_archive_name()
    path = ws.create(archive)
    (path / f"{archive}.rar").write_bytes(b"RARDATA")
    (path / f"{archive}.par2").write_bytes(b"PAR")
    source = tmp_path / "s.bin"
    source.write_bytes(b"x")
    nzb = tmp_path / "out.nzb"
    nzb.write_text("<nzb></nzb>", encoding="utf-8")
    job = _job(tmp_path, archive, "pw", source, path)
    job.state = JobState.FAILED
    job.nzb_path = str(nzb)
    db.insert_job(job)
    from pypostx.jobs import ArticlePlan

    db.replace_article_plan(
        job.job_id,
        [
            ArticlePlan(
                job_id=job.job_id,
                article_index=1,
                file_name=f"{archive}.rar",
                file_index=1,
                file_count=1,
                part=1,
                part_total=1,
                offset=0,
                size=7,
                status=ArticleStatus.SUCCESS,
                message_id="abc@PyPostX",
            )
        ],
    )
    recovered = recover_jobs(db, ws)
    assert any(j.job_id == job.job_id and j.state == JobState.COMPLETED for j in recovered)
    db.close()


def test_orphan_workspace_quarantined(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    ws = WorkspaceManager(tmp_path / "usenet_tmp", db)
    orphan = ws.tmp_dir / ("O" * 50)
    orphan.mkdir()
    (orphan / "x.rar").write_bytes(b"x")
    found = ws.scan_orphans([])
    assert found
    rows = db.list_orphans()
    assert any("O" * 50 in r["path"] for r in rows)
    assert orphan.exists()  # never auto-deleted
    db.close()


@pytest.mark.e2e
def test_end_to_end_rar_par2_upload_nzb_restore(tmp_path: Path) -> None:
    cert, key = generate_self_signed_cert(tmp_path / "certs")
    srv = FakeNntpServer(certfile=cert, keyfile=key)
    srv.start()
    try:
        settings = _settings(tmp_path, srv.bound_port)
        settings.monitor_dir.mkdir(parents=True)
        settings.output_dir.mkdir(parents=True)
        original = settings.monitor_dir / "test.bin"
        payload = b"PyPostX-e2e-" + bytes(range(256)) * 50
        original.write_bytes(payload)
        orig_hash = hashlib.sha256(payload).hexdigest()

        archive = random_archive_name()
        password = random_archive_password()
        db = Database(settings.db_path)
        wsman = WorkspaceManager(settings.tmp_dir, db)
        ws = wsman.create(archive)
        create_encrypted_rar(
            settings=settings,
            workspace=ws,
            archive_name=archive,
            source=original,
            password=password,
        )
        generate_par2(settings=settings, workspace=ws, archive_name=archive)
        files = wsman.list_upload_files(archive)
        assert files[0].suffix == ".rar"
        job = _job(tmp_path, archive, password, original, ws)
        job.state = JobState.READY_TO_POST
        job.files = [p.name for p in files]
        db.insert_job(job)
        plans = plan_job_articles(job_id=job.job_id, files=files, article_size=settings.article_size)
        db.replace_article_plan(job.job_id, plans)

        pool = ConnectionPool(settings, ssl_context=_ssl_ctx())
        pool.start()
        uploader = ArticleUploader(settings=settings, db=db, pool=pool)
        assert uploader.upload_job(job, ws)
        pool.close()

        successful = db.list_successful_articles(job.job_id)
        assert len(successful) == len(plans)
        xml = build_nzb_xml(
            job=job,
            successful=successful,
            groups=list(settings.groups),
            password=password,
        )
        nzb_path = write_nzb_atomic(
            output_dir=settings.output_dir, nzb_name=original.name + ".nzb", content=xml
        )
        ids = parse_nzb_message_ids(nzb_path)
        posted_ids = [a.message_id for a in srv.articles]
        assert set(ids) <= set(posted_ids)
        assert len(ids) == len(successful)

        # Reconstruct via NZB Message-IDs only (yEnc name= is obfuscated per article).
        by_mid = {a.message_id: a for a in srv.articles}
        rar_name = files[0].name
        rar_parts = sorted(
            [p for p in successful if p.file_name == rar_name],
            key=lambda p: p.part,
        )
        assert rar_parts
        yenc_names: set[str] = set()
        for p in rar_parts:
            body = by_mid[p.message_id].body
            assert rar_name.encode() not in body
            for line in body.split(b"\r\n"):
                if line.startswith(b"=ybegin"):
                    yenc_names.add(line.split(b"name=")[1].decode())
        assert len(yenc_names) == len(rar_parts)
        assert all("." not in n for n in yenc_names)
        assert rar_name in xml

        chunks = [yenc_decode_body(by_mid[p.message_id].body) for p in rar_parts]
        rebuilt = tmp_path / "rebuilt.rar"
        rebuilt.write_bytes(b"".join(chunks))
        dest = tmp_path / "restored"
        extracted = extract_rar(settings.rar_path, rebuilt, password, dest)
        restored_hash = hashlib.sha256(extracted.read_bytes()).hexdigest()
        assert restored_hash == orig_hash
        db.close()
    finally:
        srv.stop()


@pytest.mark.e2e
def test_crash_before_cleanup_keeps_data(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    ws = WorkspaceManager(tmp_path / "usenet_tmp", db)
    archive = random_archive_name()
    path = ws.create(archive)
    (path / f"{archive}.rar").write_bytes(b"keep-me")
    source = tmp_path / "upload" / "orig.bin"
    source.parent.mkdir()
    source.write_bytes(b"original-must-remain")
    job = _job(tmp_path, archive, "pw", source, path)
    job.state = JobState.GENERATING_NZB
    db.insert_job(job)
    # crash before COMPLETED → original + workspace remain
    assert source.exists()
    assert (path / f"{archive}.rar").exists()
    db.close()
    db2 = Database(tmp_path / "db.sqlite3")
    ws2 = WorkspaceManager(tmp_path / "usenet_tmp", db2)
    job2 = db2.get_job(job.job_id)
    assert job2 is not None
    assert job2.state != JobState.COMPLETED
    assert source.exists()
    assert ws2.path_for(archive).exists()
    db2.close()
