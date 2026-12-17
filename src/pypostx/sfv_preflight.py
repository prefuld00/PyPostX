"""SFV preflight integrity gate (before RAR/PAR2/POST).

Uses pure-Python CRC32 matching ``cksfv -g`` semantics: each SFV is verified
relative to its own directory (basename entries). No shell is involved.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from pypostx.sfv import SfvError, file_crc32, parse_sfv
from pypostx.utils import ensure_dir, is_under

logger = logging.getLogger("pypostx.sfv_preflight")

_UNSAFE_NAME = re.compile(r"[\x00-\x1f]")


class SfvPreflightError(RuntimeError):
    """Raised when SFV preflight fails (caller moves source to error_path)."""

    def __init__(self, report: "SfvPreflightReport") -> None:
        self.report = report
        super().__init__(report.summary)


class ErrorMoveError(RuntimeError):
    """SFV failed and relocating the source to error_path also failed."""


@dataclass(frozen=True)
class FileFingerprint:
    """Snapshot used to detect TOCTOU changes between SFV pass and RAR."""

    relative: str
    size: int
    mtime_ns: int
    crc32: int


@dataclass
class SfvPreflightReport:
    ok: bool
    job_label: str
    summary: str
    skipped: bool = False
    fingerprints: tuple[FileFingerprint, ...] = ()
    sfv_files: tuple[str, ...] = ()
    failures: list[str] = field(default_factory=list)

    def format_detail(self) -> str:
        lines = [
            "SFV preflight " + ("PASSED" if self.ok else "FAILED"),
            f"Job: {self.job_label}",
        ]
        if self.sfv_files:
            lines.append("SFV: " + ", ".join(self.sfv_files))
        if self.failures:
            lines.extend(self.failures)
        elif self.summary:
            lines.append(self.summary)
        return "\n".join(lines)


def _safe_basename(name: str) -> str | None:
    raw = name.strip().replace("\\", "/")
    base = Path(raw).name
    if not base or base in {".", ".."}:
        return None
    if _UNSAFE_NAME.search(base):
        return None
    if "/" in base or "\\" in base:
        return None
    return base


def _read_sfv_entries(sfv_path: Path) -> list[tuple[str, int]]:
    if sfv_path.is_symlink() or not sfv_path.is_file():
        raise SfvError(f"SFV missing or not a regular file: {sfv_path.name}")
    try:
        text = sfv_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise SfvError(f"cannot read SFV {sfv_path.name}: {exc}") from exc
    if text.startswith("\ufeff"):
        text = text[1:]
    # Detect completely non-empty but unparseable payload as invalid syntax.
    meaningful = [
        ln.strip()
        for ln in text.splitlines()
        if ln.strip() and not ln.strip().startswith(";") and not ln.strip().startswith("#")
    ]
    entries = parse_sfv(text)
    if meaningful and not entries:
        raise SfvError(f"Invalid SFV syntax: {sfv_path.name}")
    if not entries:
        raise SfvError(f"SFV has no file entries: {sfv_path.name}")
    cleaned: list[tuple[str, int]] = []
    for name, crc in entries:
        base = _safe_basename(name)
        if base is None:
            raise SfvError(f"Invalid SFV entry name in {sfv_path.name}: {name!r}")
        cleaned.append((base, crc))
    return cleaned


def _verify_one_sfv(sfv_path: Path) -> tuple[list[str], list[FileFingerprint]]:
    """Return (failure lines, fingerprints) for one SFV. Empty failures = OK."""
    entries = _read_sfv_entries(sfv_path)
    base = sfv_path.parent
    failures: list[str] = []
    fingerprints: list[FileFingerprint] = []
    for name, expected in entries:
        target = base / name
        if target.is_symlink():
            failures.append(f"File: {name}\nReason: refusing symlink target")
            continue
        if not target.is_file():
            failures.append(f"File missing: {name}")
            continue
        try:
            st = target.stat()
            actual = file_crc32(target)
        except OSError as exc:
            failures.append(f"File: {name}\nReason: cannot read ({exc})")
            continue
        if actual != expected:
            failures.append(
                f"File: {name}\n"
                f"Expected CRC: {expected:08X}\n"
                f"Actual CRC: {actual:08X}\n"
                f"Reason: CRC mismatch"
            )
            continue
        fingerprints.append(
            FileFingerprint(
                relative=name,
                size=int(st.st_size),
                mtime_ns=int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))),
                crc32=actual,
            )
        )
    return failures, fingerprints


def run_sfv_preflight(source: Path) -> SfvPreflightReport:
    """Hard SFV integrity gate for a stable monitor source (file or folder)."""
    label = source.name
    if source.is_symlink():
        return SfvPreflightReport(
            ok=False,
            job_label=label,
            summary="Source is a symlink (refused)",
            failures=["Reason: refusing symlink source"],
        )
    if not source.exists():
        return SfvPreflightReport(
            ok=False,
            job_label=label,
            summary="Source missing",
            failures=["Reason: source path does not exist"],
        )

    if source.is_dir():
        sfvs = sorted(
            p
            for p in source.rglob("*.sfv")
            if p.is_file() and not p.is_symlink()
        )
        if not sfvs:
            return SfvPreflightReport(
                ok=False,
                job_label=label,
                summary="No SFV present in folder job",
                failures=["Reason: SFV missing (folder jobs require at least one *.sfv)"],
            )
        all_failures: list[str] = []
        all_fps: list[FileFingerprint] = []
        sfv_names: list[str] = []
        for sfv in sfvs:
            sfv_names.append(str(sfv.relative_to(source)))
            try:
                fails, fps = _verify_one_sfv(sfv)
            except SfvError as exc:
                all_failures.append(f"SFV: {sfv.name}\nReason: {exc}")
                continue
            # Rewriting fingerprint relative paths against job root
            for fp in fps:
                rel = str((sfv.parent / fp.relative).relative_to(source))
                all_fps.append(
                    FileFingerprint(
                        relative=rel,
                        size=fp.size,
                        mtime_ns=fp.mtime_ns,
                        crc32=fp.crc32,
                    )
                )
            for fail in fails:
                all_failures.append(f"SFV: {sfv.name}\n{fail}")
        if all_failures:
            report = SfvPreflightReport(
                ok=False,
                job_label=label,
                summary="SFV preflight failed",
                sfv_files=tuple(sfv_names),
                failures=all_failures,
            )
            return report
        return SfvPreflightReport(
            ok=True,
            job_label=label,
            summary=f"SFV preflight passed ({len(sfvs)} sfv, {len(all_fps)} file(s))",
            sfv_files=tuple(sfv_names),
            fingerprints=tuple(all_fps),
        )

    # Single-file job: only enforce when a sibling SFV references this basename.
    if not source.is_file():
        return SfvPreflightReport(
            ok=False,
            job_label=label,
            summary="Source is not a regular file or directory",
            failures=["Reason: unsupported source type"],
        )
    parent = source.parent
    sfvs = sorted(p for p in parent.glob("*.sfv") if p.is_file() and not p.is_symlink())
    referencing: list[Path] = []
    for sfv in sfvs:
        try:
            entries = _read_sfv_entries(sfv)
        except SfvError:
            continue
        if any(name == source.name for name, _ in entries):
            referencing.append(sfv)
    if not referencing:
        return SfvPreflightReport(
            ok=True,
            job_label=label,
            summary="No sibling SFV references this file; preflight skipped (non-scene single file)",
            skipped=True,
        )
    all_failures = []
    all_fps: list[FileFingerprint] = []
    for sfv in referencing:
        try:
            fails, fps = _verify_one_sfv(sfv)
        except SfvError as exc:
            all_failures.append(f"SFV: {sfv.name}\nReason: {exc}")
            continue
        # Only keep fingerprint for the job file itself
        for fp in fps:
            if fp.relative == source.name:
                all_fps.append(fp)
        for fail in fails:
            # Fail the job if *any* entry in a referencing SFV is bad (cksfv -g semantics)
            all_failures.append(f"SFV: {sfv.name}\n{fail}")
    if all_failures:
        return SfvPreflightReport(
            ok=False,
            job_label=label,
            summary="SFV preflight failed",
            sfv_files=tuple(p.name for p in referencing),
            failures=all_failures,
        )
    return SfvPreflightReport(
        ok=True,
        job_label=label,
        summary=f"SFV preflight passed ({len(referencing)} sfv)",
        sfv_files=tuple(p.name for p in referencing),
        fingerprints=tuple(all_fps),
    )


def verify_fingerprints(source: Path, fingerprints: tuple[FileFingerprint, ...]) -> None:
    """Fail closed if SFV-checked bytes changed before RAR starts."""
    if not fingerprints:
        return
    for fp in fingerprints:
        if source.is_dir():
            target = source / fp.relative
        else:
            target = source if fp.relative == source.name else source.parent / fp.relative
        if target.is_symlink() or not target.is_file():
            raise SfvPreflightError(
                SfvPreflightReport(
                    ok=False,
                    job_label=source.name,
                    summary=f"Source changed after SFV pass: {fp.relative} missing",
                    failures=[f"File missing after SFV pass: {fp.relative}"],
                )
            )
        st = target.stat()
        mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
        if int(st.st_size) != fp.size or mtime_ns != fp.mtime_ns:
            actual = file_crc32(target)
            if actual != fp.crc32:
                raise SfvPreflightError(
                    SfvPreflightReport(
                        ok=False,
                        job_label=source.name,
                        summary=f"Source changed after SFV pass: {fp.relative}",
                        failures=[
                            f"File: {fp.relative}",
                            f"Expected CRC: {fp.crc32:08X}",
                            f"Actual CRC: {actual:08X}",
                            "Reason: file modified between SFV preflight and RAR",
                        ],
                    )
                )
            raise SfvPreflightError(
                SfvPreflightReport(
                    ok=False,
                    job_label=source.name,
                    summary=f"Source metadata changed after SFV pass: {fp.relative}",
                    failures=[
                        f"File: {fp.relative}",
                        "Reason: size/mtime changed between SFV preflight and RAR",
                    ],
                )
            )


def _unique_error_dest(error_root: Path, name: str) -> Path:
    """Collision-safe destination under error_root (never overwrite)."""
    # Sanitize name: basename only, no separators / traversal
    safe = Path(name).name
    if not safe or safe in {".", ".."} or "/" in safe or "\\" in safe:
        raise ErrorMoveError(f"refusing unsafe destination name: {name!r}")
    if _UNSAFE_NAME.search(safe):
        raise ErrorMoveError(f"refusing unsafe destination name: {name!r}")
    candidate = error_root / safe
    if not candidate.exists() and not candidate.is_symlink():
        return candidate
    for n in range(1, 1000):
        alt = error_root / f"{safe}__error_{n:03d}"
        if not alt.exists() and not alt.is_symlink():
            return alt
    raise ErrorMoveError(f"too many error collisions for {safe!r}")


def move_source_to_error(
    source: Path,
    *,
    error_root: Path,
    monitor_dir: Path,
) -> Path:
    """Atomically relocate a failed job source into error_root.

    Moves the whole folder for directory jobs, or the single file for file jobs.
    Never deletes the source unless the destination is confirmed present.
    """
    if source.is_symlink():
        raise ErrorMoveError("refusing to move symlink source")
    if not source.exists():
        raise ErrorMoveError(f"source vanished before error move: {source}")

    mon = monitor_dir.resolve()
    ensure_dir(error_root, mode=0o700)
    err = error_root.resolve()
    try:
        src = source.resolve()
    except OSError as exc:
        raise ErrorMoveError(f"cannot resolve source: {exc}") from exc

    if src == mon:
        raise ErrorMoveError("refusing to move monitor directory itself")
    if not is_under(src, mon):
        raise ErrorMoveError(f"source escapes monitor_dir: {src}")
    if err == mon:
        raise ErrorMoveError("error_path must not equal monitor_dir")
    if is_under(err, mon):
        raise ErrorMoveError("error_path must not be inside monitor_dir")
    if is_under(mon, err):
        raise ErrorMoveError("monitor_dir must not be inside error_path")

    dest = _unique_error_dest(error_root, src.name)

    # Same-filesystem rename is atomic; otherwise copytree/copy2 then remove.
    try:
        os.rename(src, dest)
    except OSError:
        try:
            if src.is_dir():
                shutil.copytree(src, dest, symlinks=False, dirs_exist_ok=False)
            else:
                shutil.copy2(src, dest)
        except OSError as exc:
            # Clean partial dest if created
            if dest.exists():
                try:
                    if dest.is_dir():
                        shutil.rmtree(dest)
                    else:
                        dest.unlink()
                except OSError:
                    pass
            raise ErrorMoveError(f"copy to error_path failed: {exc}") from exc
        # Only remove source after dest verified
        if not dest.exists():
            raise ErrorMoveError("destination missing after copy")
        try:
            if src.is_dir():
                shutil.rmtree(src)
            else:
                src.unlink()
        except OSError as exc:
            raise ErrorMoveError(
                f"destination written but source remove failed (data preserved in both places): {exc}"
            ) from exc

    if not dest.exists():
        raise ErrorMoveError("destination missing after move")
    if src.exists():
        raise ErrorMoveError("source still present after move")
    logger.info("Moved failed job to error path: %s", dest)
    return dest
