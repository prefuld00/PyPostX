"""Integrity chain: first-divergence detection for SFV-after-Usenet failures."""

from __future__ import annotations

import zlib
from pathlib import Path

from pypostx.integrity import (
    compare_rar_sha256,
    find_first_divergence,
    nntp_dot_stuff_article,
    nntp_dot_unstuff_article,
    run_folder_integrity_chain,
)
from pypostx.sfv import verify_sfv_file


def _write_sfv(path: Path, entries: list[tuple[str, Path]]) -> None:
    lines = []
    for name, file_path in entries:
        crc = zlib.crc32(file_path.read_bytes()) & 0xFFFFFFFF
        lines.append(f"{name} {crc:08x}\r\n")
    path.write_text("".join(lines), encoding="ascii")


def test_nntp_dot_stuff_roundtrip() -> None:
    article = (
        b"From: a@b\r\nNewsgroups: alt.test\r\nSubject: x\r\nMessage-ID: <1@x>\r\n\r\n"
        b"hello\r\n"
        b".leading\r\n"
        b"ok\r\n"
        b".\r\n"
    )
    stuffed = nntp_dot_stuff_article(article)
    assert b"\r\n..leading\r\n" in stuffed
    restored = nntp_dot_unstuff_article(stuffed)
    assert b"\r\n.leading\r\n" in restored
    assert restored.endswith(b"ok\r\n")


def test_find_first_divergence_reports_offsets() -> None:
    d = find_first_divergence(
        b"abcde",
        b"abXde",
        article_part=3,
        article_offset=1000,
        stage="article_reassembly",
    )
    assert d.local_offset == 2
    assert d.global_offset == 1002
    assert d.expected == ord("c")
    assert d.actual == ord("X")


def test_compare_rar_sha256_classification() -> None:
    same = compare_rar_sha256("Aa", "aa")
    assert same["match"] is True
    diff = compare_rar_sha256("aa", "bb")
    assert diff["match"] is False
    assert "upload" in diff["implication"].lower() or "NZB" in diff["implication"]


def test_golden_folder_integrity_chain_passes(tmp_path: Path) -> None:
    release = tmp_path / "Alkien-Honor_the_Gods-SINGLE-WEB-2023-XTC_iNT"
    release.mkdir()
    # Hostile-ish payloads inside scene layout
    (release / "00-zero.bin").write_bytes(b"\x00" * 64)
    (release / "01-all-bytes.bin").write_bytes(bytes(range(256)) * 4)
    (release / "02-space-tab.bin").write_bytes(b" \t" + bytes([0xF6, 0xDF]) * 200)
    (release / "03-crlf.bin").write_bytes(b"a\r\nb\nc\r")
    track = release / "01-alkien-honor_the_gods.mp3"
    track.write_bytes(b"ID3" + bytes(range(256)) * 1000)
    sfv = release / "00-alkien-honor_the_gods-single-web-2023-xtc.sfv"
    _write_sfv(
        sfv,
        [
            ("00-zero.bin", release / "00-zero.bin"),
            ("01-all-bytes.bin", release / "01-all-bytes.bin"),
            ("02-space-tab.bin", release / "02-space-tab.bin"),
            ("03-crlf.bin", release / "03-crlf.bin"),
            ("01-alkien-honor_the_gods.mp3", track),
        ],
    )
    verify_sfv_file(sfv)

    out = tmp_path / "integrity"
    report = run_folder_integrity_chain(
        source=release,
        password="IntegrityTracePass99",
        report_dir=out,
    )
    assert report.divergence is None
    assert all(s.ok for s in report.stages)
    names = [row["stage"] for row in report.matrix]
    assert "original" in names
    assert "article_reassembly" in names
    assert "cksfv_final" in names
    assert (out / "final.json").is_file()
    assert (out / "rar.json").is_file()
