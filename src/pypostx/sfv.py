"""Scene SFV verification (cksfv -g semantics) in pure Python 3.

Used after RAR pack+extract so a bad folder layout or corrupted member
fails the job *before* NNTP POST — matching the user's ``cksfv -g`` gate.
"""

from __future__ import annotations

import re
import zlib
from pathlib import Path

# filename + optional whitespace + 8 hex CRC (cksfv / scene SFV)
_SFV_LINE = re.compile(
    r"^(?P<name>.+?)\s+(?P<crc>[0-9A-Fa-f]{8})\s*$"
)


class SfvError(RuntimeError):
    pass


def parse_sfv(text: str) -> list[tuple[str, int]]:
    """Return (basename, expected_crc32) entries; ignore comments/blank."""
    entries: list[tuple[str, int]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(";") or line.startswith("#"):
            continue
        match = _SFV_LINE.match(line)
        if not match:
            continue
        name = match.group("name").strip().replace("\\", "/")
        # SFV paths are basenames next to the .sfv (cksfv -g cwd = sfv dir).
        name = Path(name).name
        if not name or name in (".", ".."):
            continue
        entries.append((name, int(match.group("crc"), 16)))
    return entries


def file_crc32(path: Path) -> int:
    crc = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            crc = zlib.crc32(chunk, crc)
    return crc & 0xFFFFFFFF


def verify_sfv_file(sfv_path: Path) -> None:
    """Verify one SFV the way ``cksfv -g`` does (relative to the SFV directory)."""
    if not sfv_path.is_file():
        raise SfvError(f"SFV missing: {sfv_path}")
    try:
        text = sfv_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise SfvError(f"cannot read SFV {sfv_path}: {exc}") from exc
    # Strip UTF-8 BOM if present
    if text.startswith("\ufeff"):
        text = text[1:]
    entries = parse_sfv(text)
    if not entries:
        raise SfvError(f"SFV has no file entries: {sfv_path}")
    base = sfv_path.parent
    errors: list[str] = []
    for name, expected in entries:
        target = base / name
        if not target.is_file():
            errors.append(f"{name}: missing")
            continue
        actual = file_crc32(target)
        if actual != expected:
            errors.append(f"{name}: CRC {actual:08X} != {expected:08X}")
    if errors:
        raise SfvError(
            f"SFV check failed for {sfv_path.name}: " + "; ".join(errors)
        )


def verify_sfv_tree(root: Path) -> int:
    """Find every ``*.sfv`` under *root* and verify; return count checked."""
    if not root.is_dir():
        raise SfvError(f"SFV check root is not a directory: {root}")
    sfvs = sorted(p for p in root.rglob("*.sfv") if p.is_file() and not p.is_symlink())
    if not sfvs:
        return 0
    for sfv in sfvs:
        verify_sfv_file(sfv)
    return len(sfvs)
