"""SFV preflight integrity gate tests."""

from __future__ import annotations

import zlib
from pathlib import Path

import pytest

from pypostx.config import Settings
from pypostx.jobs import JobState
from pypostx.sfv_preflight import (
    ErrorMoveError,
    move_source_to_error,
    run_sfv_preflight,
    verify_fingerprints,
)


def _crc(data: bytes) -> str:
    return f"{zlib.crc32(data) & 0xFFFFFFFF:08x}"


def _write_release(root: Path, *, corrupt: str | None = None) -> Path:
    release = root / "ReleaseName"
    release.mkdir()
    files = {
        "01.mp3": b"track-one-audio-bytes",
        "02.mp3": b"track-two-audio-bytes",
        "03.mp3": b"track-three-audio-bytes",
    }
    lines = []
    for name, data in files.items():
        payload = b"CORRUPT" + data if name == corrupt else data
        (release / name).write_bytes(payload)
        lines.append(f"{name} {_crc(data)}")
    (release / "00-Release.sfv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return release


def test_sfv_preflight_pass_folder(tmp_path: Path) -> None:
    release = _write_release(tmp_path)
    report = run_sfv_preflight(release)
    assert report.ok
    assert not report.skipped
    assert len(report.fingerprints) == 3


def test_sfv_preflight_fail_crc(tmp_path: Path) -> None:
    release = _write_release(tmp_path, corrupt="02.mp3")
    report = run_sfv_preflight(release)
    assert not report.ok
    assert any("CRC mismatch" in f for f in report.failures)
    assert any("02.mp3" in f for f in report.failures)


def test_sfv_preflight_fail_missing_file(tmp_path: Path) -> None:
    release = _write_release(tmp_path)
    (release / "02.mp3").unlink()
    report = run_sfv_preflight(release)
    assert not report.ok
    assert any("File missing: 02.mp3" in f for f in report.failures)


def test_sfv_preflight_fail_malformed_sfv(tmp_path: Path) -> None:
    release = tmp_path / "BadRel"
    release.mkdir()
    (release / "00.sfv").write_text("this is not a valid sfv line at all\n", encoding="utf-8")
    (release / "a.mp3").write_bytes(b"x")
    report = run_sfv_preflight(release)
    assert not report.ok
    assert any("Invalid SFV syntax" in f or "Invalid SFV" in report.summary for f in report.failures) or (
        "Invalid SFV syntax" in report.summary
    )


def test_sfv_preflight_fail_no_sfv_in_folder(tmp_path: Path) -> None:
    release = tmp_path / "NoSfv"
    release.mkdir()
    (release / "a.mp3").write_bytes(b"x")
    report = run_sfv_preflight(release)
    assert not report.ok
    assert "SFV missing" in report.summary or any("SFV missing" in f for f in report.failures)


def test_sfv_preflight_single_file_skip_without_sfv(tmp_path: Path) -> None:
    f = tmp_path / "movie.iso"
    f.write_bytes(b"iso-bytes")
    report = run_sfv_preflight(f)
    assert report.ok
    assert report.skipped


def test_sfv_preflight_single_file_with_sfv(tmp_path: Path) -> None:
    data = b"single-track"
    f = tmp_path / "01-track.mp3"
    f.write_bytes(data)
    (tmp_path / "track.sfv").write_text(f"01-track.mp3 {_crc(data)}\n", encoding="utf-8")
    report = run_sfv_preflight(f)
    assert report.ok
    assert not report.skipped


def test_move_folder_to_error(tmp_path: Path) -> None:
    monitor = tmp_path / "upload"
    err = tmp_path / "error"
    monitor.mkdir()
    err.mkdir()
    release = _write_release(monitor, corrupt="01.mp3")
    dest = move_source_to_error(release, error_root=err, monitor_dir=monitor)
    assert dest == err / "ReleaseName"
    assert dest.is_dir()
    assert (dest / "00-Release.sfv").is_file()
    assert (dest / "01.mp3").is_file()
    assert not release.exists()


def test_move_single_file_does_not_move_monitor(tmp_path: Path) -> None:
    monitor = tmp_path / "upload"
    err = tmp_path / "error"
    monitor.mkdir()
    err.mkdir()
    f = monitor / "only.mp3"
    f.write_bytes(b"x")
    (monitor / "keep.mp3").write_bytes(b"y")
    dest = move_source_to_error(f, error_root=err, monitor_dir=monitor)
    assert dest == err / "only.mp3"
    assert dest.is_file()
    assert (monitor / "keep.mp3").is_file()
    assert monitor.is_dir()


def test_move_collision_suffix(tmp_path: Path) -> None:
    monitor = tmp_path / "upload"
    err = tmp_path / "error"
    monitor.mkdir()
    err.mkdir()
    (err / "ReleaseName").mkdir()
    release = _write_release(monitor)
    dest = move_source_to_error(release, error_root=err, monitor_dir=monitor)
    assert dest.name == "ReleaseName__error_001"


def test_move_refuses_monitor_itself(tmp_path: Path) -> None:
    monitor = tmp_path / "upload"
    err = tmp_path / "error"
    monitor.mkdir()
    err.mkdir()
    with pytest.raises(ErrorMoveError, match="monitor directory"):
        move_source_to_error(monitor, error_root=err, monitor_dir=monitor)


def test_fingerprint_detects_change(tmp_path: Path) -> None:
    release = _write_release(tmp_path)
    report = run_sfv_preflight(release)
    assert report.ok
    (release / "02.mp3").write_bytes(b"changed-after-sfv")
    with pytest.raises(Exception, match="changed|modified|mtime"):
        verify_fingerprints(release, report.fingerprints)


def test_scheduler_sfv_fail_blocks_rar(tmp_path: Path) -> None:
    from pypostx.monitor import StableSource
    from pypostx.scheduler import BotEngine

    monitor = tmp_path / "upload"
    nzb = tmp_path / "nzb"
    err = tmp_path / "usenet_error"
    monitor.mkdir()
    nzb.mkdir()
    err.mkdir()
    release = _write_release(monitor, corrupt="02.mp3")
    settings = Settings(
        work_dir=tmp_path,
        monitor_dir=monitor,
        output_dir=nzb,
        sfv_preflight_check=True,
        gen_par2=False,
        par2_pct=0,
        compress=True,
        connections=1,
        threads=1,
    )
    engine = BotEngine(settings)
    try:
        item = StableSource(path=release, size=1, mtime=0.0, is_dir=True)
        job = engine._create_job(item)
        assert engine._sfv_preflight_gate(job) is False
        job2 = engine.db.get_job(job.job_id)
        assert job2 is not None
        assert job2.state == JobState.ERROR
        assert (err / "ReleaseName").is_dir()
        ws = settings.tmp_dir / job.archive_name
        assert not ws.exists() or not list(ws.glob("*.rar"))
    finally:
        engine.db.close()


def test_scheduler_sfv_disabled_skips_gate(tmp_path: Path) -> None:
    from pypostx.monitor import StableSource
    from pypostx.scheduler import BotEngine

    monitor = tmp_path / "upload"
    nzb = tmp_path / "nzb"
    monitor.mkdir()
    nzb.mkdir()
    release = monitor / "PlainFolder"
    release.mkdir()
    (release / "a.bin").write_bytes(b"data")
    settings = Settings(
        work_dir=tmp_path,
        monitor_dir=monitor,
        output_dir=nzb,
        sfv_preflight_check=False,
        gen_par2=False,
        par2_pct=0,
        connections=1,
        threads=1,
    )
    engine = BotEngine(settings)
    try:
        item = StableSource(path=release, size=1, mtime=0.0, is_dir=True)
        job = engine._create_job(item)
        assert job.state == JobState.QUEUED
        assert release.exists()
    finally:
        engine.db.close()
