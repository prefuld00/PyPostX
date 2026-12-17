"""Unit tests: randomness, yEnc, articles, NZB, SQLite, RAR/PAR2 cmds."""

from __future__ import annotations

import errno
import io
import json
import logging
import math
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from pypostx.article import (
    build_article,
    plan_articles_for_file,
    plan_job_articles,
    resolve_subject,
    resolve_yenc_file_name,
)
from pypostx.config import Settings
from pypostx.database import Database
from pypostx.jobs import ArticlePlan, ArticleStatus, Job, JobState
from pypostx.monitor import DirectoryMonitor
from pypostx.nzb import build_nzb_xml, parse_nzb_message_ids, write_nzb_atomic
from pypostx.par2 import build_par2_command, generate_par2
from pypostx.progress import (
    ProgressReporter,
    format_duration,
    par2_overall_percent,
    parse_par2_progress,
    parse_rar_percent,
    render_bar,
)
from pypostx.rar import build_rar_command, list_payload_files, list_rar_volumes
from pypostx.utils import (
    atomic_write_text,
    ensure_runtime_dirs,
    format_message_id,
    is_no_space_error,
    message_id_uuid,
    random_archive_name,
    random_archive_password,
    random_from_header,
    scrub_secrets,
    utc_now_iso,
    safe_archive_stem,
    safe_rmtree,
)
from pypostx.workspace import WorkspaceManager
from pypostx.yenc import crc32_bytes, yenc_decode_body, yenc_encode, build_yenc_article_body


def test_random_archive_name_length() -> None:
    name = random_archive_name(50)
    assert len(name) == 50
    assert re.fullmatch(r"[A-Za-z0-9]{50}", name)


def test_random_password_length() -> None:
    pw = random_archive_password(99)
    assert len(pw) == 99
    assert re.fullmatch(r"[A-Za-z0-9]{99}", pw)


def test_random_from_ngpost_shape() -> None:
    frm = random_from_header(13, "PyPostX")
    assert re.fullmatch(r"[A-Za-z0-9]{13}@PyPostX\.com", frm)


def test_message_id_uuid_id128() -> None:
    uid = message_id_uuid()
    assert re.fullmatch(r"[0-9a-f]{32}", uid)
    assert format_message_id(uid, "PyPostX").endswith("@PyPostX")
    assert "-" not in uid


def test_pool_backoff_does_not_stack_per_connection(tmp_path: Path) -> None:
    from pypostx.connections import ConnectionPool

    pool = ConnectionPool(
        Settings(
            work_dir=tmp_path,
            reconnect_initial_sec=5.0,
            reconnect_max_sec=300.0,
            reconnect_jitter_sec=0.0,
            connections=4,
        )
    )
    with pool._lock:
        pool._schedule_backoff_locked()
        attempt = pool._backoff_attempt
        until = pool._next_retry_at
        for _ in range(39):
            pool._schedule_backoff_locked()
        assert pool._backoff_attempt == attempt == 1
        assert pool._next_retry_at == until
    pool.close()


def test_watchdog_ignores_article_idle_during_prep() -> None:
    from pypostx.jobs import HealthState
    from pypostx.watchdog import Watchdog, WatchdogSnapshot

    settings = Settings(
        work_dir=Path("/tmp"),
        watchdog_interval_sec=0.05,
        no_progress_sec=0.2,
        worker_heartbeat_sec=60.0,
    )
    stuck: list[str] = []
    now = time.monotonic()

    def snap() -> WatchdogSnapshot:
        return WatchdogSnapshot(
            health=HealthState.HEALTHY,
            last_activity_at=time.monotonic(),
            last_article_at=now - 10.0,  # would be "stuck" if posting
            monitor_ok=True,
            pool_idle=40,
            pool_total=40,
            active_jobs=1,
            phase="prep",
        )

    wd = Watchdog(settings, get_snapshot=snap, on_stuck=lambda s: stuck.extend(s.notes))
    wd.start()
    time.sleep(0.35)
    wd.stop()
    assert stuck == []


def test_watchdog_detects_article_stall_while_posting() -> None:
    from pypostx.jobs import HealthState
    from pypostx.watchdog import Watchdog, WatchdogSnapshot

    settings = Settings(
        work_dir=Path("/tmp"),
        watchdog_interval_sec=0.05,
        no_progress_sec=0.15,
        worker_heartbeat_sec=60.0,
    )
    stuck: list[str] = []
    now = time.monotonic()

    def snap() -> WatchdogSnapshot:
        return WatchdogSnapshot(
            health=HealthState.HEALTHY,
            last_activity_at=time.monotonic(),
            last_article_at=now - 10.0,
            monitor_ok=True,
            pool_idle=10,
            pool_total=40,
            active_jobs=1,
            phase="posting",
        )

    wd = Watchdog(settings, get_snapshot=snap, on_stuck=lambda s: stuck.extend(s.notes))
    wd.start()
    time.sleep(0.35)
    wd.stop()
    assert any("no article progress" in n for n in stuck)


def test_connection_drop_detection() -> None:
    from pypostx.uploader import _is_connection_drop

    assert _is_connection_drop("connection closed while reading response")
    assert _is_connection_drop("SSL: UNEXPECTED_EOF")
    assert _is_connection_drop("The read operation timed out")
    assert not _is_connection_drop("timed out waiting for NNTP connection (4/4 down)")
    assert not _is_connection_drop("441 Posting not allowed")


def test_rar_command_uses_hp() -> None:
    cmd = build_rar_command(
        rar_path=Path("/usr/bin/rar"),
        archive_path=Path("/tmp/x/abc.rar"),
        source=Path("/tmp/file.bin"),
        password="SecretPass99",
    )
    assert cmd[0] == "/usr/bin/rar"
    assert "a" in cmd
    assert "-idp" in cmd
    # Password goes to rar's stdin, never into argv (/proc/<pid>/cmdline).
    assert "-hp" in cmd
    assert not any("SecretPass99" in arg for arg in cmd)
    # -cfg- blocks switch injection via ~/.rarrc or the RAR env variable.
    assert "-cfg-" in cmd


def test_par2_command_redundancy() -> None:
    cmd = build_par2_command(
        par2_path=Path("/usr/bin/par2"),
        workspace=Path("/tmp/ws"),
        archive_name="ArchName",
        redundancy=100,
    )
    assert "-r100" in cmd
    assert "c" in cmd
    assert "-l" in cmd
    assert "-q" not in cmd


def test_rar_size_is_not_par2_or_article_size() -> None:
    cmd = build_rar_command(
        rar_path=Path("/usr/bin/rar"),
        archive_path=Path("/tmp/x/abc.rar"),
        source=Path("/tmp/file.bin"),
        password="SecretPass99",
        volume_size_mb=500,
    )
    assert "-v500m" in cmd
    assert not any(arg.startswith("-r") for arg in cmd)
    par2 = build_par2_command(
        par2_path=Path("/usr/bin/par2"),
        workspace=Path("/tmp/ws"),
        archive_name="ArchName",
        redundancy=100,
    )
    assert "-r100" in par2
    assert not any(arg.startswith("-v") for arg in par2)


def test_par2_pct_zero_skips_generation(tmp_path: Path) -> None:
    settings = Settings(work_dir=tmp_path, par2_pct=0, gen_par2=True)
    created = generate_par2(settings=settings, workspace=tmp_path, archive_name="Nope")
    assert created == []
    assert list(tmp_path.glob("*.par2")) == []


def test_list_rar_volumes_prefers_part_files(tmp_path: Path) -> None:
    (tmp_path / "Arch.part1.rar").write_bytes(b"a")
    (tmp_path / "Arch.part2.rar").write_bytes(b"b")
    vols = list_rar_volumes(tmp_path, "Arch")
    assert [p.name for p in vols] == ["Arch.part1.rar", "Arch.part2.rar"]


def test_par2_progress_parse_and_overall() -> None:
    assert parse_par2_progress("Constructing: 40.0%") == ("Constructing", 40.0)
    assert parse_par2_progress("Constructing: done.") == ("Constructing", 100.0)
    assert parse_par2_progress("Processing: 12.3%") == ("Processing", 12.3)
    assert parse_par2_progress("Computing Reed Solomon matrix.") == ("Computing matrix", 0.0)
    assert parse_par2_progress("Writing recovery packets") == ("Writing recovery", 0.0)
    assert abs(par2_overall_percent("Constructing", 0) - 2.0) < 0.01
    assert abs(par2_overall_percent("Constructing", 100) - 5.0) < 0.01
    assert abs(par2_overall_percent("Processing", 0) - 5.0) < 0.01
    assert abs(par2_overall_percent("Processing", 100) - 50.0) < 0.01
    assert par2_overall_percent("Writing recovery", 0) == 50.0
    assert par2_overall_percent("Writing verification", 0) == 98.5
    assert par2_overall_percent("Done", 0) == 100.0
    assert parse_rar_percent("  45%") == 45.0
    bar = render_bar(50, width=10)
    assert len(bar) == 10
    assert "█" in bar
    assert format_duration(75) == "1m 15s"
    assert format_duration(3661) == "1h 01m"


def test_progress_eta_is_realistic() -> None:
    class Clock:
        def __init__(self) -> None:
            self.t = 0.0

        def __call__(self) -> float:
            return self.t

    clock = Clock()
    reporter = ProgressReporter("PAR2", clock=clock, stream=io.StringIO())
    clock.t = 2.5
    reporter.update(10.0, "Processing")
    clock.t = 5.0
    state = reporter.update(20.0, "Processing")
    assert state.eta_sec is not None
    # Recent rate: 10% / 2.5s = 4%/s → remaining 80% ≈ 20s (+5% margin).
    # Linear from start is similar; ETA uses max of candidates.
    assert 18.0 <= state.eta_sec <= 45.0
    line = state.format_line()
    assert "20.0%" in line
    assert "ETA" in line
    assert "ETA --" not in line


def test_progress_eta_during_par2_write_from_bytes() -> None:
    """PAR2 Writing recovery: ETA from measured .par2 growth rate."""

    class Clock:
        def __init__(self) -> None:
            self.t = 0.0

        def __call__(self) -> float:
            return self.t

    clock = Clock()
    reporter = ProgressReporter("PAR2", clock=clock, stream=io.StringIO())
    clock.t = 2.0
    reporter.update(25.0, "Processing")
    clock.t = 10.0
    reporter.update(50.0, "Processing")
    clock.t = 12.0
    reporter.update_bytes(50_000_000, 400_000_000, phase="Writing recovery", map_start=50.0)
    clock.t = 16.0
    state = reporter.update_bytes(
        150_000_000, 400_000_000, phase="Writing recovery", map_start=50.0
    )
    # 100 MiB in 4s → 25 MiB/s; 250 MiB left → ~10s (+5%).
    assert state.eta_sec is not None
    assert 8.0 <= state.eta_sec <= 16.0
    assert "ETA --" not in state.format_line()
    assert state.percent >= 50.0
    reporter.finish(ok=True)


def test_progress_eta_not_stuck_at_few_seconds() -> None:
    """Processing must not report a tiny ETA while half the bar (write) remains."""

    class Clock:
        def __init__(self) -> None:
            self.t = 0.0

        def __call__(self) -> float:
            return self.t

    clock = Clock()
    reporter = ProgressReporter("PAR2", clock=clock, stream=io.StringIO())
    clock.t = 1.0
    reporter.update(5.0, "Processing")
    clock.t = 60.0
    state = reporter.update(50.0, "Processing")
    assert state.eta_sec is not None
    # At mid-job after 1 minute, remaining write half ⇒ ETA well above a few seconds.
    assert state.eta_sec >= 30.0
    reporter.finish(ok=True)


def test_tty_progress_bar_is_not_logged_as_info(caplog) -> None:
    stream = io.StringIO()
    stream.isatty = lambda: True  # type: ignore[method-assign]
    with caplog.at_level(logging.INFO, logger="pypostx.progress"):
        reporter = ProgressReporter("RAR", stream=stream)
        reporter.update(10.0, "writing")
        reporter.update(50.0, "writing")
        reporter.finish(ok=True)
    assert "RAR [" not in caplog.text
    assert "finished in" in caplog.text
    assert "\r" in stream.getvalue()


def test_monitor_logs_new_incoming(tmp_path: Path, caplog) -> None:
    settings = Settings(monitor_dir=tmp_path, stability_checks=3)
    monitor = DirectoryMonitor(settings)
    (tmp_path / "ubuntu.iso").write_bytes(b"abc")
    with caplog.at_level(logging.INFO, logger="pypostx.monitor"):
        monitor.scan_once()
        monitor.scan_once()
    assert caplog.text.count("NEW incoming file ubuntu.iso") == 1
    assert "Stable file ready" not in caplog.text


def test_monitor_accepts_folder_tree(tmp_path: Path, caplog) -> None:
    settings = Settings(monitor_dir=tmp_path, stability_checks=2)
    monitor = DirectoryMonitor(settings)
    root = tmp_path / "Film.Name.1080p.x264"
    sub = root / "extras"
    sub.mkdir(parents=True)
    (root / "Film.Name.mkv").write_bytes(b"video")
    (root / "Film.Name.nfo").write_bytes(b"nfo")
    (sub / "sample.mkv").write_bytes(b"sample")
    with caplog.at_level(logging.INFO, logger="pypostx.monitor"):
        assert monitor.scan_once() == []
        ready = monitor.scan_once()
    assert len(ready) == 1
    assert ready[0].is_dir
    assert ready[0].path == root
    assert ready[0].size == len(b"video") + len(b"nfo") + len(b"sample")
    assert "Stable folder ready" in caplog.text
    # Nested folder must not become its own top-level job.
    assert all(r.path == root for r in ready)


def test_rar_command_recurses_directories(tmp_path: Path) -> None:
    folder = tmp_path / "Release.Name"
    folder.mkdir()
    (folder / "a.mkv").write_bytes(b"x")
    cmd = build_rar_command(
        rar_path=Path("/usr/bin/rar"),
        archive_path=tmp_path / "A.rar",
        source=folder,
        password="SecretPass99",
        no_root_folder=True,
    )
    assert "-r" in cmd
    # ngPost RAR_NO_ROOT_FOLDER: trailing sep → folder contents, not Folder/file.
    assert cmd[-2] == str(folder.resolve()) + os.sep or cmd[-1] == str(folder.resolve()) + os.sep
    assert any(a.endswith(os.sep) and a.rstrip(os.sep).endswith("Release.Name") for a in cmd)
    file_cmd = build_rar_command(
        rar_path=Path("/usr/bin/rar"),
        archive_path=tmp_path / "B.rar",
        source=folder / "a.mkv",
        password="",
    )
    assert "-r" not in file_cmd
    assert file_cmd[-1] == str(folder / "a.mkv")

    keep_root = build_rar_command(
        rar_path=Path("/usr/bin/rar"),
        archive_path=tmp_path / "C.rar",
        source=folder,
        password="",
        no_root_folder=False,
    )
    assert keep_root[-1] == str(folder.resolve()) or keep_root[-2] == str(folder.resolve())
    assert not any(a.endswith(os.sep) and "Release.Name" in a for a in keep_root)


def test_assert_rar_folder_layout_ngpost() -> None:
    from pypostx.rar import assert_rar_folder_layout, RarError

    assert_rar_folder_layout(
        ["00-rel.sfv", "01-track.mp3"],
        source_name="Alkien-Honor_the_Gods-SINGLE-WEB-2023-XTC_iNT",
        no_root_folder=True,
    )
    with pytest.raises(RarError, match="root folder"):
        assert_rar_folder_layout(
            [
                "Alkien-Honor_the_Gods-SINGLE-WEB-2023-XTC_iNT/00-rel.sfv",
                "Alkien-Honor_the_Gods-SINGLE-WEB-2023-XTC_iNT/01-track.mp3",
                "Alkien-Honor_the_Gods-SINGLE-WEB-2023-XTC_iNT",
            ],
            source_name="Alkien-Honor_the_Gods-SINGLE-WEB-2023-XTC_iNT",
            no_root_folder=True,
        )
    assert_rar_folder_layout(
        ["Rel/a.mp3", "Rel"],
        source_name="Rel",
        no_root_folder=False,
    )
    with pytest.raises(RarError, match="expected root folder"):
        assert_rar_folder_layout(
            ["a.mp3"],
            source_name="Rel",
            no_root_folder=False,
        )


def test_assert_sfv_basenames_packed(tmp_path: Path) -> None:
    from pypostx.rar import (
        assert_sfv_basenames_packed,
        parse_sfv_entry_names,
        RarError,
    )

    release = tmp_path / "Alkien-Honor_the_Gods-SINGLE-WEB-2023-XTC_iNT"
    release.mkdir()
    sfv = release / "00-alkien-honor_the_gods-single-web-2023-xtc.sfv"
    sfv.write_bytes(b"01-alkien-honor_the_gods.mp3 06ead4f1\r\n")
    assert parse_sfv_entry_names(sfv) == ["01-alkien-honor_the_gods.mp3"]

    assert_sfv_basenames_packed(
        ["00-alkien-honor_the_gods-single-web-2023-xtc.sfv", "01-alkien-honor_the_gods.mp3"],
        source=release,
        no_root_folder=True,
    )
    with pytest.raises(RarError, match="flat member"):
        assert_sfv_basenames_packed(
            [
                "Alkien-Honor_the_Gods-SINGLE-WEB-2023-XTC_iNT/01-alkien-honor_the_gods.mp3",
                "Alkien-Honor_the_Gods-SINGLE-WEB-2023-XTC_iNT/00-alkien-honor_the_gods-single-web-2023-xtc.sfv",
            ],
            source=release,
            no_root_folder=True,
        )


def test_rar_directory_archive_members_are_flat(tmp_path: Path) -> None:
    """Regression: folder sources must not nest ReleaseName/ inside the RAR."""
    rar_bin = shutil.which("rar")
    if not rar_bin:
        pytest.skip("rar binary not installed")

    from pypostx.rar import assert_rar_folder_layout, list_rar_members

    release = tmp_path / "Alkien-Honor_the_Gods-SINGLE-WEB-2023-XTC_iNT"
    release.mkdir()
    sfv = release / "00-alkien-honor_the_gods-single-web-2023-xtc.sfv"
    mp3 = release / "01-alkien-honor_the_gods.mp3"
    sfv.write_text("01-alkien-honor_the_gods.mp3 a1b2c3d4\n", encoding="ascii")
    mp3.write_bytes(b"fake-mp3-payload")

    archive = tmp_path / "out.rar"
    cmd = build_rar_command(
        rar_path=Path(rar_bin),
        archive_path=archive,
        source=release,
        password="SecretPass99",
        no_root_folder=True,
    )
    assert any(arg.endswith(os.sep) for arg in cmd)
    subprocess.run(cmd, check=True, capture_output=True, input=b"SecretPass99\n")

    members = list_rar_members(Path(rar_bin), archive, "SecretPass99")
    assert "00-alkien-honor_the_gods-single-web-2023-xtc.sfv" in members
    assert "01-alkien-honor_the_gods.mp3" in members
    assert_rar_folder_layout(
        members,
        source_name=release.name,
        no_root_folder=True,
    )
    assert not any(release.name in m for m in members)


def test_list_rar_members_aggregates_multivolume(tmp_path: Path) -> None:
    """RAR 5+ vb on part1 alone omits members that start in later volumes."""
    rar_bin = shutil.which("rar")
    if not rar_bin:
        pytest.skip("rar binary not installed")

    from pypostx.rar import list_rar_members, list_rar_volumes

    release = tmp_path / "Scene.Rel-GROUP"
    release.mkdir()
    # Scene-like volumes: enough data that -v1m spans multiple outer volumes.
    names = ["rel.rar"] + [f"rel.r{i:02d}" for i in range(0, 5)]
    for name in names:
        (release / name).write_bytes(os.urandom(400_000))
    (release / "rel.nfo").write_text("nfo\n", encoding="ascii")
    (release / "rel.sfv").write_text(
        "\n".join(f"{n} deadbeef" for n in names) + "\n", encoding="ascii"
    )

    ws = tmp_path / "ws"
    ws.mkdir()
    archive = ws / "outer.rar"
    cmd = [
        rar_bin,
        "a",
        "-ep1",
        "-m0",
        "-idp",
        "-cfg-",
        "-hp",
        "-v1m",
        str(archive),
        str(release.resolve()) + os.sep,
        "-r",
    ]
    subprocess.run(cmd, check=True, capture_output=True, cwd=ws, input=b"SecretPass99\n")
    volumes = list_rar_volumes(ws, "outer")
    assert len(volumes) >= 2

    only_first = list_rar_members(Path(rar_bin), volumes[0], "SecretPass99")
    all_members = list_rar_members(
        Path(rar_bin), volumes[0], "SecretPass99", volumes=volumes
    )
    assert "rel.r00" in all_members
    assert "rel.rar" in all_members
    assert "rel.sfv" in all_members
    # Volume-1-only listing is incomplete for this set (regression guard).
    assert set(only_first) != set(all_members) or len(all_members) >= len(names)


def test_yenc_roundtrip_and_crc() -> None:
    data = b" .=.\r\n\t" + bytes(range(256)) + b"hello."
    encoded, crc = yenc_encode(data)
    assert crc == crc32_bytes(data)
    body = build_yenc_article_body(
        data,
        part=1,
        total=1,
        file_size=len(data),
        file_name="f.bin",
        begin=1,
        end=len(data),
    )
    assert b"=ybegin" in body
    assert b"=ypart" in body
    assert b"=yend" in body
    assert body.endswith(b".\r\n")
    decoded = yenc_decode_body(body)
    assert decoded == data


def _strip_trailing_ws_per_line(body: bytes) -> bytes:
    """Simulate NNTP/peers that strip trailing SPACE/TAB on each line."""
    from pypostx.yenc import strip_trailing_ws_per_line

    return strip_trailing_ws_per_line(body)


def test_yenc_escapes_trailing_space_and_tab() -> None:
    # 0xF6 → SPACE, 0xDF → TAB after +42 encoding — always escaped now.
    for raw_b, label in ((0xF6, "space"), (0xDF, "tab")):
        data = bytearray(b"A" * 128)
        data[127] = raw_b
        encoded, _crc = yenc_encode(bytes(data), line_length=128)
        for line in encoded.split(b"\r\n"):
            if not line:
                continue
            assert len(line) <= 128, f"{label}: overlong {len(line)}"
            assert not line.endswith(b" "), f"{label}: trailing SPACE"
            assert not line.endswith(b"\t"), f"{label}: trailing TAB"
        short = bytes([raw_b])
        enc_short, _ = yenc_encode(short, line_length=128)
        assert not enc_short.rstrip(b"\r\n").endswith((b" ", b"\t"))


def test_yenc_survives_nntp_trailing_whitespace_strip() -> None:
    from pypostx.yenc import truncate_lines, verify_article_body_integrity

    data = bytearray(b"B" * 400)
    data[127] = 0xF6
    data[255] = 0xDF
    data[-1] = 0xF6
    body = build_yenc_article_body(
        bytes(data),
        part=1,
        total=1,
        file_size=len(data),
        file_name="f.bin",
        begin=1,
        end=len(data),
    )
    verify_article_body_integrity(body, bytes(data))
    assert yenc_decode_body(_strip_trailing_ws_per_line(body)) == bytes(data)
    assert yenc_decode_body(truncate_lines(body, 128)) == bytes(data)


def test_yenc_no_content_line_ends_with_whitespace_random() -> None:
    import secrets

    for _ in range(20):
        data = secrets.token_bytes(8192)
        encoded, _ = yenc_encode(data, line_length=128)
        for line in encoded.split(b"\r\n"):
            if not line:
                continue
            assert len(line) <= 128
            assert not line.endswith(b" "), line[-8:]
            assert not line.endswith(b"\t"), line[-8:]


def test_yenc_always_escapes_space_and_tab_bytes() -> None:
    # Mid-line whitespace-producing bytes must be escaped (not only at EOL).
    data = bytes([0xF6, 0xDF])  # encode to SPACE, TAB
    encoded, _ = yenc_encode(data, line_length=128)
    assert b"=" in encoded
    assert b" " not in encoded.split(b"\r\n")[0]
    assert b"\t" not in encoded.split(b"\r\n")[0]


def test_yenc_full_article_size_survives_hostile_transport() -> None:
    import secrets
    from pypostx.yenc import verify_article_body_integrity

    data = secrets.token_bytes(716800)
    body = build_yenc_article_body(
        data,
        part=1,
        total=1,
        file_size=len(data),
        file_name="vol.rar",
        begin=1,
        end=len(data),
    )
    verify_article_body_integrity(body, data)


def test_article_segmentation_matches_ngpost(tmp_path: Path) -> None:
    size = 716800 * 2 + 100
    blob = tmp_path / "blob.bin"
    blob.write_bytes(b"A" * size)
    plans = plan_articles_for_file(
        job_id="j",
        file_path=blob,
        file_index=1,
        file_count=1,
        start_index=1,
        article_size=716800,
    )
    assert len(plans) == math.ceil(size / 716800)
    assert plans[0].size == 716800
    assert plans[-1].size == 100
    assert plans[0].offset == 0
    assert plans[1].offset == 716800


def test_article_plan_sizes(tmp_path: Path) -> None:
    f1 = tmp_path / "a.rar"
    f2 = tmp_path / "a.par2"
    f1.write_bytes(b"x" * 10)
    f2.write_bytes(b"y" * 20)
    plans = plan_job_articles(job_id="j", files=[f1, f2], article_size=716800)
    assert [p.file_name for p in plans] == ["a.rar", "a.par2"]
    assert plans[0].size == 10
    assert plans[1].size == 20


def test_subject_obfuscation_is_uuid() -> None:
    uid = "a" * 32
    subj = resolve_subject(
        obfuscate=True, uuid_part=uid, file_name="MeinFilm.mkv.001", part=1, part_total=9
    )
    assert subj == uid
    assert "MeinFilm" not in subj
    plain = resolve_subject(
        obfuscate=False, uuid_part=uid, file_name="MeinFilm.mkv.001", part=1, part_total=9
    )
    assert "MeinFilm.mkv.001" in plain


def test_build_article_obfuscated_headers(tmp_path: Path) -> None:
    f = tmp_path / "ObfName.rar"
    f.write_bytes(b"payload-data-here")
    settings = Settings(obfuscate=True, work_dir=tmp_path)
    plan = ArticlePlan(
        job_id="j",
        article_index=1,
        file_name=f.name,
        file_index=1,
        file_count=1,
        part=1,
        part_total=1,
        offset=0,
        size=f.stat().st_size,
    )
    built = build_article(plan=plan, file_path=f, settings=settings, job_poster="fixed@PyPostX.com")
    headers = built.headers.decode()
    assert "MeinFilm" not in headers
    assert "Original" not in headers
    assert built.message_id.endswith("@PyPostX")
    assert f"Message-ID: <{built.message_id}>" in headers
    assert re.search(r"Subject: [0-9a-f]{32}\r\n", headers)
    assert "From: " in headers
    assert "fixed@PyPostX.com" not in headers  # obfuscate uses random per article
    # yEnc name must not leak the archive filename or an extension indexers key on
    assert f.name not in built.body.decode("latin-1")
    assert built.yenc_file_name != f.name
    assert "." not in built.yenc_file_name
    assert f"name={built.yenc_file_name}".encode() in built.body
    assert b".rar" not in built.body
    assert b"ObfName" not in built.body


def test_yenc_name_obfuscation_breaks_indexer_grouping(tmp_path: Path) -> None:
    """Same file, two parts → two unrelated yEnc names; NZB still has real name."""
    f = tmp_path / "SecretArchive.part1.rar"
    f.write_bytes(b"A" * 40)
    settings = Settings(
        obfuscate=True,
        work_dir=tmp_path,
        article_size=20,
        yenc_name_min_length=32,
        yenc_name_max_length=40,
    )
    plans = plan_articles_for_file(
        job_id="j",
        file_path=f,
        file_index=1,
        file_count=1,
        start_index=1,
        article_size=20,
    )
    assert len(plans) == 2
    built = [
        build_article(plan=p, file_path=f, settings=settings, job_poster=None) for p in plans
    ]
    names = [b.yenc_file_name for b in built]
    assert names[0] != names[1]
    for name in names:
        assert re.fullmatch(r"[A-Za-z0-9]{32,40}", name)
        assert "." not in name
        assert "Secret" not in name
        assert "rar" not in name.lower()
    # NZB subjects keep the real filename for client assembly
    for b in built:
        b.plan.status = ArticleStatus.SUCCESS
        b.plan.message_id = b.message_id
    job = Job(
        job_id="j",
        source_path=str(f),
        source_size=40,
        source_mtime=0,
        source_hash=None,
        archive_name="SecretArchive",
        archive_password="pw",
        workspace=str(tmp_path),
        state=JobState.COMPLETED,
        created_at=utc_now_iso(),
        updated_at=utc_now_iso(),
    )
    xml = build_nzb_xml(
        job=job,
        successful=[b.plan for b in built],
        groups=["alt.binaries.test"],
        password="pw",
    )
    assert "SecretArchive.part1.rar" in xml
    assert names[0] not in xml
    assert names[1] not in xml


def test_resolve_yenc_file_name_plain_passthrough() -> None:
    assert (
        resolve_yenc_file_name(
            obfuscate=False, file_name="keep.me.rar", min_length=32, max_length=62
        )
        == "keep.me.rar"
    )


def test_sqlite_job_and_article_retry(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.sqlite3")
    now = utc_now_iso()
    job = Job(
        job_id="jid",
        source_path="/tmp/in.bin",
        source_size=1,
        source_mtime=0,
        source_hash=None,
        archive_name="A" * 50,
        archive_password="P" * 99,
        workspace=str(tmp_path / "ws"),
        state=JobState.QUEUED,
        created_at=now,
        updated_at=now,
    )
    db.insert_job(job)
    plan = ArticlePlan(
        job_id="jid",
        article_index=1,
        file_name="A.rar",
        file_index=1,
        file_count=1,
        part=1,
        part_total=1,
        offset=0,
        size=10,
        message_id="old@ngPost",
        status=ArticleStatus.FAILED,
    )
    db.replace_article_plan("jid", [plan])
    db.update_article("jid", 1, status=ArticleStatus.SUCCESS, message_id="new@ngPost", attempt=2)
    arts = db.list_successful_articles("jid")
    assert arts[0].message_id == "new@ngPost"
    assert db.list_pending_articles("jid") == []
    db.close()


def test_nzb_only_successful_ids(tmp_path: Path) -> None:
    now = utc_now_iso()
    job = Job(
        job_id="jid",
        source_path="/tmp/in.bin",
        source_size=1,
        source_mtime=0,
        source_hash=None,
        archive_name="Arch",
        archive_password="secret",
        workspace="ws",
        state=JobState.GENERATING_NZB,
        created_at=now,
        updated_at=now,
        groups="alt.binaries.test",
    )
    ok = [
        ArticlePlan(
            job_id="jid",
            article_index=1,
            file_name="Arch.rar",
            file_index=1,
            file_count=2,
            part=1,
            part_total=1,
            offset=0,
            size=10,
            message_id="aaa@ngPost",
            status=ArticleStatus.SUCCESS,
        ),
        ArticlePlan(
            job_id="jid",
            article_index=2,
            file_name="Arch.par2",
            file_index=2,
            file_count=2,
            part=1,
            part_total=1,
            offset=0,
            size=10,
            message_id="bbb@ngPost",
            status=ArticleStatus.SUCCESS,
        ),
    ]
    xml = build_nzb_xml(job=job, successful=ok, groups=["alt.binaries.test"], password="secret")
    assert "aaa@ngPost" in xml
    assert "bbb@ngPost" in xml
    assert "ccc@ngPost" not in xml
    assert xml.find("Arch.rar") < xml.find("Arch.par2")
    path = write_nzb_atomic(output_dir=tmp_path, nzb_name="in.bin.nzb", content=xml)
    ids = parse_nzb_message_ids(path)
    assert ids == ["aaa@ngPost", "bbb@ngPost"]


def test_atomic_write_text_concurrent_same_path(tmp_path: Path) -> None:
    dest = tmp_path / "pypostx.status.json"
    errors: list[BaseException] = []

    def writer(n: int) -> None:
        try:
            for i in range(40):
                atomic_write_text(dest, json.dumps({"n": n, "i": i}))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    payload = json.loads(dest.read_text(encoding="utf-8"))
    assert "n" in payload
    leftover = list(tmp_path.glob(".pypostx.status.json.*.tmp"))
    assert leftover == []


def test_is_no_space_error() -> None:
    assert is_no_space_error(OSError(28, "No space left on device"))
    assert is_no_space_error(OSError(errno.ENOSPC, "No space left on device"))
    wrapped = RuntimeError("wrap")
    wrapped.__cause__ = OSError(28, "No space left on device")
    assert is_no_space_error(wrapped)
    assert not is_no_space_error(OSError(2, "No such file"))
    assert not is_no_space_error(ValueError("nope"))


def test_wait_for_disk_space_stops_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypostx.utils import wait_for_disk_space

    calls = {"n": 0}
    frees = [1024, 1024, 10 * 1024 * 1024]

    def fake_free(_path: Path) -> int:
        i = min(calls["n"], len(frees) - 1)
        calls["n"] += 1
        return frees[i]

    monkeypatch.setattr("pypostx.utils.free_disk_bytes", fake_free)
    waits: list[tuple[int, int]] = []
    assert wait_for_disk_space(
        [tmp_path],
        5 * 1024 * 1024,
        should_stop=lambda: False,
        poll_sec=0.01,
        on_waiting=lambda free, need: waits.append((free, need)),
    )
    assert waits
    assert calls["n"] >= 3

    stop = {"v": False}
    calls["n"] = 0
    frees[:] = [100, 100, 100]

    def should_stop() -> bool:
        if calls["n"] >= 2:
            stop["v"] = True
        return stop["v"]

    assert not wait_for_disk_space(
        [tmp_path],
        5 * 1024 * 1024,
        should_stop=should_stop,
        poll_sec=0.01,
    )


def test_atomic_write_enospc_cleans_temp_and_reraises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "status.json"
    dest.write_text("old", encoding="utf-8")

    def boom(*_a: object, **_k: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "fsync", boom)
    with pytest.raises(OSError) as ei:
        atomic_write_text(dest, "new-status-payload")
    assert ei.value.errno == errno.ENOSPC
    assert dest.read_text(encoding="utf-8") == "old"
    assert list(tmp_path.glob(".status.json.*.tmp")) == []


def test_shutdown_kills_child_process() -> None:
    import subprocess

    from pypostx.processes import kill_all_processes, _register_pid

    child = subprocess.Popen(["sleep", "60"], start_new_session=True)
    assert child.pid is not None
    _register_pid(child.pid)
    kill_all_processes()
    child.wait(timeout=3)
    assert child.returncode is not None
    assert child.returncode != 0


def test_request_shutdown_aborts_run_process() -> None:
    from pypostx.processes import request_shutdown, run_process

    def stopper() -> None:
        time.sleep(0.25)
        request_shutdown()

    threading.Thread(target=stopper, daemon=True).start()
    started = time.monotonic()
    code, _output = run_process(["sleep", "30"])
    assert time.monotonic() - started < 5
    assert code != 0


def test_safe_archive_stem_sanitizes_and_truncates() -> None:
    assert safe_archive_stem(Path("Mein Film.mkv"), 50) == "Mein_Film"
    assert safe_archive_stem(Path("ok-name_1.bin"), 50) == "ok-name_1"
    assert safe_archive_stem(Path("abc.iso"), 2) == "ab"
    assert safe_archive_stem(Path(".hidden"), 50) == "hidden"
    assert safe_archive_stem(Path("@@@.bin"), 50) == "archive"


def test_rar_command_omits_hp_without_password() -> None:
    cmd = build_rar_command(
        rar_path=Path("/usr/bin/rar"),
        archive_path=Path("/tmp/x/abc.rar"),
        source=Path("/tmp/file.bin"),
        password="",
    )
    assert not any(arg.startswith("-hp") for arg in cmd)


def test_settings_validate_rejects_unusable_values(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="article_size"):
        Settings(work_dir=tmp_path, article_size=0)
    with pytest.raises(ValueError, match="connections"):
        Settings(work_dir=tmp_path, connections=0)
    with pytest.raises(ValueError, match="par2_pct"):
        Settings(work_dir=tmp_path, par2_pct=-1)
    with pytest.raises(ValueError, match="tmp_dir_name"):
        Settings(work_dir=tmp_path, tmp_dir_name="../oops")
    with pytest.raises(ValueError, match="worker_heartbeat_sec"):
        Settings(work_dir=tmp_path, worker_heartbeat_sec=0)


def test_settings_changed_flags_are_accepted(tmp_path: Path) -> None:
    settings = Settings(
        work_dir=tmp_path,
        compress=False,
        gen_name=False,
        gen_pass=False,
        gen_par2=False,
        par2_pct=0,
        rar_size=100,
        rar_no_root_folder=False,
        tmp_dir_name="scratch",
        stability_interval_sec=2.5,
        worker_heartbeat_sec=30.0,
    )
    assert settings.compress is False
    assert settings.par2_enabled is False
    assert settings.tmp_dir == tmp_path / "scratch"
    assert settings.rar_size == 100
    assert settings.rar_no_root_folder is False


def test_list_payload_files_falls_back_to_raw_copy(tmp_path: Path) -> None:
    (tmp_path / "film.mkv").write_bytes(b"video")
    (tmp_path / "film.par2").write_bytes(b"parity")
    payload = list_payload_files(tmp_path, "film")
    assert [p.name for p in payload] == ["film.mkv"]


def test_workspace_upload_order_without_rar(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    ws = WorkspaceManager(tmp_path / "usenet_tmp", db)
    source = tmp_path / "clip.mkv"
    source.write_bytes(b"payload-bytes")
    dest = ws.stage_source("clip", source)
    (ws.path_for("clip") / "clip.par2").write_bytes(b"p")
    (ws.path_for("clip") / "clip.vol00+01.par2").write_bytes(b"v")
    names = [p.name for p in ws.list_upload_files("clip")]
    assert names == ["clip.mkv", "clip.par2", "clip.vol00+01.par2"]
    assert dest.read_bytes() == b"payload-bytes"
    assert ws.has_payload("clip")
    assert not ws.validate_rar("clip")
    db.close()


def test_monitor_uses_stability_interval_while_pending(tmp_path: Path) -> None:
    settings = Settings(
        monitor_dir=tmp_path,
        monitor_sec_delay_scan=5.0,
        stability_interval_sec=0.4,
        stability_checks=3,
    )
    monitor = DirectoryMonitor(settings)
    assert monitor._scan_delay() == 5.0
    (tmp_path / "incoming.bin").write_bytes(b"abc")
    monitor.scan_once()
    assert monitor._scan_delay() == 0.4


def test_ensure_runtime_dirs_creates_project_folders(tmp_path: Path) -> None:
    settings = Settings(
        work_dir=tmp_path,
        monitor_dir=tmp_path / "usenet_upload",
        output_dir=tmp_path / "nzb2",
    )
    ensure_runtime_dirs(settings)
    assert (tmp_path / "usenet_upload").is_dir()
    assert (tmp_path / "nzb2").is_dir()
    assert (tmp_path / "usenet_tmp").is_dir()
    assert (tmp_path / "data").is_dir()
    assert (tmp_path / "logs").is_dir()


def test_workspace_isolation(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    ws = WorkspaceManager(tmp_path / "usenet_tmp", db)
    a = ws.create("A" * 50)
    b = ws.create("B" * 50)
    (a / "A.rar").write_text("a")
    (b / "B.rar").write_text("b")
    assert a != b
    assert (a / "A.rar").read_text() == "a"
    assert not (a / "B.rar").exists()
    db.close()


def test_create_job_honors_gen_name_and_gen_pass(tmp_path: Path) -> None:
    from pypostx.monitor import StableSource
    from pypostx.scheduler import BotEngine

    settings = Settings(
        work_dir=tmp_path,
        monitor_dir=tmp_path / "usenet_upload",
        output_dir=tmp_path / "nzb2",
        gen_name=False,
        gen_pass=False,
        compress=False,
    )
    engine = BotEngine(settings)
    src = settings.monitor_dir / "My Video.mkv"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(b"x")
    job = engine._create_job(StableSource(path=src, size=1, mtime=0.0))
    assert job.archive_name == "My_Video"
    assert job.archive_password == ""
    folder = settings.monitor_dir / "Release.Name.1080p"
    folder.mkdir()
    (folder / "a.mkv").write_bytes(b"y")
    job2 = engine._create_job(
        StableSource(path=folder, size=1, mtime=0.0, is_dir=True)
    )
    assert job2.archive_name == "Release.Name.1080p"
    engine.db.close()


def test_scrub_secrets() -> None:
    text = "AUTHINFO PASS supersecret -hpTHEPASS password=foo"
    out = scrub_secrets(text, extra_secrets=["supersecret", "THEPASS", "foo"])
    assert "supersecret" not in out
    assert "THEPASS" not in out
    assert "[REDACTED]" in out


def test_validate_archive_name_rejects_traversal() -> None:
    from pypostx.utils import validate_archive_name, workspace_file_name
    import pytest

    assert validate_archive_name("Abc_123.rarname") == "Abc_123.rarname"
    with pytest.raises(ValueError):
        validate_archive_name("../etc")
    with pytest.raises(ValueError):
        validate_archive_name("a/b")
    with pytest.raises(ValueError):
        workspace_file_name("../x.rar")
    with pytest.raises(ValueError):
        workspace_file_name("sub/x.rar")


def test_workspace_rejects_path_escape(tmp_path: Path) -> None:
    from pypostx.workspace import WorkspaceError, WorkspaceManager
    import pytest

    db = Database(tmp_path / "db.sqlite3")
    ws = WorkspaceManager(tmp_path / "usenet_tmp", db)
    with pytest.raises((ValueError, WorkspaceError)):
        ws.create("../escaped")
    db.close()


def test_article_plan_mismatch_triggers_replace(tmp_path: Path) -> None:
    from pypostx.scheduler import BotEngine
    from pypostx.jobs import ArticlePlan, ArticleStatus

    settings = Settings(
        work_dir=tmp_path,
        monitor_dir=tmp_path / "usenet_upload",
        output_dir=tmp_path / "nzb2",
        compress=False,
        gen_par2=False,
        par2_pct=0,
        gen_pass=False,
        gen_name=True,
        connections=1,
        threads=1,
    )
    engine = BotEngine(settings)
    archive = "ArchName50chars_______________________________"[:50]
    # Use random-looking valid name
    archive = "A" * 50
    ws = engine.workspace.create(archive)
    payload = ws / f"{archive}.bin"
    payload.write_bytes(b"X" * 10000)
    job = Job(
        job_id="plan-mismatch",
        source_path=str(tmp_path / "src.bin"),
        source_size=10000,
        source_mtime=0.0,
        source_hash=None,
        archive_name=archive,
        archive_password="",
        workspace=str(ws),
        state=JobState.RAR_VALID,
        created_at=utc_now_iso(),
        updated_at=utc_now_iso(),
    )
    engine.db.insert_job(job)
    engine.db.replace_article_plan(
        job.job_id,
        [
            ArticlePlan(
                job_id=job.job_id,
                article_index=1,
                file_name=payload.name,
                file_index=1,
                file_count=1,
                part=1,
                part_total=1,
                offset=0,
                size=3,
                status=ArticleStatus.PENDING,
            )
        ],
    )
    engine._finalize_prep(job)
    arts = engine.db.list_articles(job.job_id)
    assert sum(a.size for a in arts) == 10000
    engine.db.close()


def test_runtime_secret_filter_redacts_archive_password() -> None:
    from pypostx.logging_setup import SecretFilter, clear_runtime_secrets_for_tests, register_secret
    import logging

    clear_runtime_secrets_for_tests()
    register_secret("SuperSecretPass99")
    filt = SecretFilter([])
    record = logging.LogRecord(
        name="t",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="archive password is SuperSecretPass99",
        args=(),
        exc_info=None,
    )
    assert filt.filter(record)
    assert "SuperSecretPass99" not in str(record.msg)
    clear_runtime_secrets_for_tests()


def test_safe_rmtree_refuses_parent_and_symlink(tmp_path: Path) -> None:
    import pytest

    parent = tmp_path / "tmp"
    parent.mkdir()
    child = parent / "job"
    child.mkdir()
    with pytest.raises(OSError):
        safe_rmtree(parent, expected_parent=parent)
    link = parent / "link"
    link.symlink_to(child)
    with pytest.raises(OSError):
        safe_rmtree(link, expected_parent=parent)
    safe_rmtree(child, expected_parent=parent)
    assert not child.exists()


def test_subject_strips_crlf_when_not_obfuscated() -> None:
    sub = resolve_subject(
        obfuscate=False,
        uuid_part="u",
        file_name="evil\r\nBcc: x",
        part=1,
        part_total=1,
    )
    assert "\r" not in sub and "\n" not in sub
    assert "evil" in sub


def test_compress_false_rejects_folder(tmp_path: Path) -> None:
    from pypostx.scheduler import BotEngine

    settings = Settings(
        work_dir=tmp_path,
        monitor_dir=tmp_path / "usenet_upload",
        output_dir=tmp_path / "nzb2",
        compress=False,
        gen_par2=False,
        par2_pct=0,
        gen_pass=False,
        connections=1,
        threads=1,
    )
    engine = BotEngine(settings)
    folder = settings.monitor_dir / "folder"
    folder.mkdir(parents=True)
    (folder / "a.bin").write_bytes(b"x")
    job = Job(
        job_id="cf-folder",
        source_path=str(folder),
        source_size=1,
        source_mtime=0.0,
        source_hash=None,
        archive_name="A" * 50,
        archive_password="",
        workspace=str(engine.workspace.create("A" * 50)),
        state=JobState.QUEUED,
        created_at=utc_now_iso(),
        updated_at=utc_now_iso(),
    )
    engine.db.insert_job(job)
    with pytest.raises(RuntimeError, match="compress=False"):
        engine._prepare(job)
    engine.db.close()
