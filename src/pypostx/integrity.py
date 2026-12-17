"""End-to-end integrity chain for diagnosing SFV failures after Usenet roundtrips.

Produces hash/CRC matrices and finds the **first differing byte** when
reassembly diverges. Never logs secrets (no RAR/NNTP passwords).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import shutil
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from pypostx.article import build_article, plan_job_articles, read_article_bytes
from pypostx.config import Settings
from pypostx.rar import (
    assert_rar_folder_layout,
    assert_sfv_basenames_packed,
    create_encrypted_rar,
    list_rar_members,
)
from pypostx.sfv import file_crc32, parse_sfv, verify_sfv_file
from pypostx.yenc import (
    strip_trailing_ws_per_line,
    truncate_lines,
    yenc_decode_body,
)

logger = logging.getLogger("pypostx.integrity")


@dataclass
class FileDigest:
    path: str
    size: int
    sha256: str
    crc32: str | None = None


@dataclass
class Divergence:
    article_part: int
    article_offset: int
    local_offset: int
    global_offset: int
    expected: int | None
    actual: int | None
    stage: str


@dataclass
class StageResult:
    name: str
    ok: bool
    detail: str = ""
    digests: list[FileDigest] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class IntegrityReport:
    stages: list[StageResult] = field(default_factory=list)
    divergence: Divergence | None = None
    matrix: list[dict[str, str]] = field(default_factory=list)

    def add(self, stage: StageResult) -> None:
        self.stages.append(stage)
        self.matrix.append(
            {
                "stage": stage.name,
                "result": "PASS" if stage.ok else "FAIL",
                "detail": stage.detail[:200],
            }
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "matrix": self.matrix,
            "divergence": asdict(self.divergence) if self.divergence else None,
            "stages": [
                {
                    "name": s.name,
                    "ok": s.ok,
                    "detail": s.detail,
                    "digests": [asdict(d) for d in s.digests],
                    "extra": s.extra,
                }
                for s in self.stages
            ],
        }

    def write_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def digest_file(path: Path, *, with_crc: bool = False) -> FileDigest:
    return FileDigest(
        path=path.name,
        size=path.stat().st_size,
        sha256=sha256_file(path),
        crc32=f"{file_crc32(path):08X}" if with_crc else None,
    )


def nntp_dot_stuff_article(article: bytes) -> bytes:
    """Client-side NNTP dot-stuffing after the header blank line."""
    sep = article.find(b"\r\n\r\n")
    if sep < 0:
        raise ValueError("article missing header/body separator")
    headers, body = article[: sep + 4], article[sep + 4 :]
    out = bytearray()
    for raw in body.split(b"\n"):
        line = raw[:-1] if raw.endswith(b"\r") else raw
        if line == b".":
            out.extend(b".\r\n")
            continue
        if line.startswith(b"."):
            out.extend(b"." + line + b"\r\n")
        else:
            out.extend(line + b"\r\n")
    return headers + bytes(out)


def nntp_dot_unstuff_article(article: bytes) -> bytes:
    """Server/reader-side NNTP dot-unstuffing; stops at terminator line."""
    sep = article.find(b"\r\n\r\n")
    if sep < 0:
        raise ValueError("article missing header/body separator")
    headers, body = article[: sep + 4], article[sep + 4 :]
    out = bytearray()
    for raw in body.split(b"\n"):
        line = raw[:-1] if raw.endswith(b"\r") else raw
        if line == b".":
            break
        if line.startswith(b".."):
            line = line[1:]
        out.extend(line + b"\r\n")
    return headers + bytes(out)


def simulate_hostile_nntp_body(body: bytes, line_length: int) -> bytes:
    """Legal hostile transforms peers may apply to article bodies."""
    body = strip_trailing_ws_per_line(body)
    body = truncate_lines(body, line_length)
    # CRLF normalize: ensure \r\n
    body = body.replace(b"\r\n", b"\n").replace(b"\r", b"\n").replace(b"\n", b"\r\n")
    return body


def find_first_divergence(
    expected: bytes,
    actual: bytes,
    *,
    article_part: int,
    article_offset: int,
    stage: str,
) -> Divergence:
    limit = min(len(expected), len(actual))
    for i in range(limit):
        if expected[i] != actual[i]:
            return Divergence(
                article_part=article_part,
                article_offset=article_offset,
                local_offset=i,
                global_offset=article_offset + i,
                expected=expected[i],
                actual=actual[i],
                stage=stage,
            )
    return Divergence(
        article_part=article_part,
        article_offset=article_offset,
        local_offset=limit,
        global_offset=article_offset + limit,
        expected=None if len(expected) <= limit else expected[limit],
        actual=None if len(actual) <= limit else actual[limit],
        stage=stage,
    )


def _extract_rar(rar_bin: Path, archive: Path, password: str, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    import subprocess

    from pypostx.rar import assert_password_not_in_argv, password_stdin

    cmd = [str(rar_bin), "x", "-o+", "-idp", "-cfg-"]
    if password:
        cmd.append("-hp")
    cmd.extend([str(archive), str(dest) + os.sep])
    assert_password_not_in_argv(cmd, password)
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=False,
        check=False,
        input=password_stdin(password) or b"",
    )
    if proc.returncode != 0:
        raise RuntimeError(f"rar x failed exit={proc.returncode}")


def run_folder_integrity_chain(
    *,
    source: Path,
    settings: Settings | None = None,
    password: str | None = None,
    report_dir: Path | None = None,
) -> IntegrityReport:
    """SOURCE → RAR → extract/cksfv → yEnc → NNTP wire → reassemble → extract/cksfv."""
    if not source.is_dir():
        raise ValueError("integrity chain expects a folder source")
    # Throwaway archive password: random per run, never a shared constant.
    password = password or secrets.token_urlsafe(18)
    report = IntegrityReport()
    td = Path(tempfile.mkdtemp(prefix="pypostx_integrity_"))
    try:
        work = settings.work_dir if settings else td
        cfg = settings or Settings(
            work_dir=work,
            rar_size=0,
            par2_pct=0,
            gen_par2=False,
            compress=True,
            article_size=716800,
            obfuscate=True,
            rar_no_root_folder=True,
        )
        # --- source ---
        src_digests = [
            digest_file(p, with_crc=True)
            for p in sorted(source.iterdir())
            if p.is_file() and not p.is_symlink()
        ]
        sfvs = list(source.glob("*.sfv"))
        try:
            for sfv in sfvs:
                verify_sfv_file(sfv)
            report.add(
                StageResult(
                    "original",
                    True,
                    f"cksfv OK ({len(sfvs)} sfv)",
                    src_digests,
                )
            )
        except Exception as exc:
            report.add(StageResult("original", False, str(exc), src_digests))
            return report

        # --- rar ---
        ws = td / "ws"
        ws.mkdir()
        archive_name = "IntegrityArchive00000000000000000000000000000001"[:50]
        rar_set = create_encrypted_rar(
            settings=cfg,
            workspace=ws,
            archive_name=archive_name,
            source=source,
            password=password,
        )
        rar_path = rar_set.primary
        rar_sha = sha256_file(rar_path)
        members = list_rar_members(
            cfg.rar_path, rar_path, password, volumes=rar_set.volumes
        )
        assert_rar_folder_layout(
            members, source_name=source.name, no_root_folder=cfg.rar_no_root_folder
        )
        assert_sfv_basenames_packed(
            members, source=source, no_root_folder=cfg.rar_no_root_folder
        )
        report.add(
            StageResult(
                "rar_creation",
                True,
                f"sha256={rar_sha} size={rar_path.stat().st_size}",
                [digest_file(rar_path)],
                {"members": members, "rar_sha256_before_post": rar_sha},
            )
        )
        report.add(StageResult("rar_test", True, "create_encrypted_rar includes rar t"))

        # --- extract before post ---
        ext1 = td / "ext1" / source.name
        _extract_rar(cfg.rar_path, rar_path, password, ext1)
        try:
            for sfv in ext1.glob("*.sfv"):
                verify_sfv_file(sfv)
            mismatch = []
            for d in src_digests:
                got = sha256_file(ext1 / d.path)
                if got != d.sha256:
                    mismatch.append(d.path)
            ok = not mismatch
            report.add(
                StageResult(
                    "rar_extraction_pre_post",
                    ok,
                    "cksfv+sha match" if ok else f"sha mismatch: {mismatch}",
                    [digest_file(p, with_crc=True) for p in sorted(ext1.iterdir()) if p.is_file()],
                )
            )
            if not ok:
                return report
        except Exception as exc:
            report.add(StageResult("rar_extraction_pre_post", False, str(exc)))
            return report

        # --- articles / wire / reassembly ---
        plans = plan_job_articles(
            job_id="integrity", files=[rar_path], article_size=cfg.article_size
        )
        chunks: list[bytes] = []
        divergence: Divergence | None = None
        for plan in plans:
            raw = read_article_bytes(rar_path, plan)
            built = build_article(
                plan=plan,
                file_path=rar_path,
                settings=cfg,
                job_poster="integrity@PyPostX",
            )
            stuffed = nntp_dot_stuff_article(built.headers + built.body)
            sep = stuffed.find(b"\r\n\r\n")
            hdr, body = stuffed[: sep + 4], stuffed[sep + 4 :]
            hostile = simulate_hostile_nntp_body(body, cfg.yenc_line_length)
            restored = nntp_dot_unstuff_article(hdr + hostile)
            bsep = restored.find(b"\r\n\r\n")
            decoded = yenc_decode_body(restored[bsep + 4 :])
            if decoded != raw and divergence is None:
                divergence = find_first_divergence(
                    raw,
                    decoded,
                    article_part=plan.part,
                    article_offset=plan.offset,
                    stage="article_reassembly",
                )
            chunks.append(decoded)
        reassembled = b"".join(chunks)
        rar_bytes = rar_path.read_bytes()
        match = reassembled == rar_bytes
        if not match and divergence is None:
            divergence = find_first_divergence(
                rar_bytes,
                reassembled,
                article_part=0,
                article_offset=0,
                stage="article_reassembly",
            )
        report.divergence = divergence
        report.add(
            StageResult(
                "article_reassembly",
                match,
                f"reassembled_sha={hashlib.sha256(reassembled).hexdigest()}",
                extra={
                    "article_count": len(plans),
                    "rar_sha256_before_post": rar_sha,
                    "rar_sha256_reassembled": hashlib.sha256(reassembled).hexdigest(),
                },
            )
        )
        if not match:
            return report

        rebuilt = td / "rebuilt.rar"
        rebuilt.write_bytes(reassembled)
        ext2 = td / "ext2" / source.name
        _extract_rar(cfg.rar_path, rebuilt, password, ext2)
        try:
            for sfv in ext2.glob("*.sfv"):
                verify_sfv_file(sfv)
            report.add(
                StageResult(
                    "cksfv_final",
                    True,
                    "cksfv PASS after reassembly extract",
                    [digest_file(p, with_crc=True) for p in sorted(ext2.iterdir()) if p.is_file()],
                )
            )
        except Exception as exc:
            report.add(StageResult("cksfv_final", False, str(exc)))
            return report

        if report_dir is not None:
            report_dir.mkdir(parents=True, exist_ok=True)
            (report_dir / "final.json").write_text(
                json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8"
            )
            (report_dir / "rar.json").write_text(
                json.dumps(
                    {
                        "rar_sha256_before_post": rar_sha,
                        "size": rar_path.stat().st_size,
                        "members": members,
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            (report_dir / "source.json").write_text(
                json.dumps([asdict(d) for d in src_digests], indent=2) + "\n",
                encoding="utf-8",
            )
        return report
    finally:
        shutil.rmtree(td, ignore_errors=True)


def compare_rar_sha256(before_post: str, after_sab: str) -> dict[str, Any]:
    """Classify transport vs extraction when a SABnzbd RAR hash is available."""
    same = before_post.lower() == after_sab.lower()
    return {
        "rar_sha256_before_post": before_post.lower(),
        "rar_sha256_after_sab": after_sab.lower(),
        "match": same,
        "implication": (
            "Usenet transport largely excluded; focus on extract/SFV/layout"
            if same
            else "Bytes changed in upload/NZB/download path"
        ),
    }
