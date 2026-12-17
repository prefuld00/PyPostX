"""Atomic NZB generation containing only successful Message-IDs."""

from __future__ import annotations

import html
import logging
import re
import time
from collections import defaultdict
from pathlib import Path

from pypostx.jobs import ArticlePlan, Job
from pypostx.utils import atomic_write_text, ensure_dir

logger = logging.getLogger("pypostx.nzb")


class NzbError(RuntimeError):
    pass


def escape_xml(text: str) -> str:
    return html.escape(text, quote=True)


# Any <meta …> element that declares type="password", with the attributes in
# any order and either self-closed or with a body. Attribute order is not
# fixed by the NZB DTD, so matching only `type` first would miss a variant.
_PASSWORD_META_RE = re.compile(
    rb"""[ \t]*<meta\b(?=[^>]*\btype\s*=\s*['"]?password\b)[^>]*
         (?:/\s*>|>.*?</meta\s*>)[ \t]*\r?\n?""",
    re.IGNORECASE | re.DOTALL | re.VERBOSE,
)
_EMPTY_HEAD_RE = re.compile(rb"[ \t]*<head>\s*</head>[ \t]*\r?\n?", re.IGNORECASE)


def strip_password_meta(data: bytes) -> bytes:
    """Remove ``<meta type="password">`` (and a head left empty) from an NZB.

    Used before handing the NZB to a third party: the archive password must
    not leave the local disk unless the operator opted in for that target.
    """
    cleaned = _PASSWORD_META_RE.sub(b"", data)
    return _EMPTY_HEAD_RE.sub(b"", cleaned)


def contains_password_meta(data: bytes) -> bool:
    """True when an NZB payload still carries a password meta element."""
    return bool(_PASSWORD_META_RE.search(data))


def _file_sort_key(name: str) -> tuple[int, str]:
    lower = name.lower()
    if lower.endswith(".rar"):
        return (0, name)
    if lower.endswith(".par2") and ".vol" not in lower:
        return (1, name)
    if ".vol" in lower and lower.endswith(".par2"):
        return (2, name)
    return (3, name)


def build_nzb_xml(
    *,
    job: Job,
    successful: list[ArticlePlan],
    groups: list[str],
    poster: str | None = None,
    password: str | None = None,
) -> str:
    if not successful:
        raise NzbError("cannot build NZB with zero successful articles")
    for art in successful:
        if not art.message_id:
            raise NzbError(f"successful article {art.article_index} missing message_id")

    by_file: dict[str, list[ArticlePlan]] = defaultdict(list)
    for art in successful:
        by_file[art.file_name].append(art)
    file_names = sorted(by_file.keys(), key=_file_sort_key)
    file_count = len(file_names)
    date = int(time.time())
    poster_val = poster or ""

    lines: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<!DOCTYPE nzb PUBLIC "-//newzBin//DTD NZB 1.1//EN" "http://www.newzbin.com/DTD/nzb/nzb-1.1.dtd">',
        '<nzb xmlns="http://www.newzbin.com/DTD/2003/nzb">',
    ]
    if password:
        lines.append("  <head>")
        lines.append(f'    <meta type="password">{escape_xml(password)}</meta>')
        lines.append("  </head>")

    for file_i, name in enumerate(file_names, start=1):
        arts = sorted(by_file[name], key=lambda a: a.part)
        subject = (
            f"[{file_i:0{len(str(file_count))}d}/{file_count}] - "
            f"&quot;{escape_xml(name)}&quot; yEnc (1/{arts[0].part_total})"
        )
        lines.append(
            f'  <file poster="{escape_xml(poster_val)}" date="{date}" subject="{subject}">'
        )
        lines.append("    <groups>")
        for grp in groups:
            lines.append(f"      <group>{escape_xml(grp)}</group>")
        lines.append("    </groups>")
        lines.append("    <segments>")
        for art in arts:
            mid = art.message_id or ""
            lines.append(
                f'      <segment bytes="{art.size}" number="{art.part}">{escape_xml(mid)}</segment>'
            )
        lines.append("    </segments>")
        lines.append("  </file>")
    lines.append("</nzb>")
    return "\n".join(lines) + "\n"


def write_nzb_atomic(
    *,
    output_dir: Path,
    nzb_name: str,
    content: str,
    mode: int = 0o600,
) -> Path:
    ensure_dir(output_dir)
    if not nzb_name.endswith(".nzb"):
        nzb_name = nzb_name + ".nzb"
    dest = output_dir / nzb_name
    atomic_write_text(dest, content, mode=mode)
    logger.info("NZB written: %s", dest)
    return dest


def verify_nzb(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    if "<nzb" not in text or "</nzb>" not in text:
        raise NzbError(f"NZB missing nzb root: {path}")
    if "<segment" not in text:
        raise NzbError(f"NZB has no segments: {path}")


def parse_nzb_message_ids(path: Path) -> list[str]:
    """Extract segment Message-IDs without a full XML parser (no XXE surface)."""
    import re

    text = path.read_text(encoding="utf-8")
    return [m.strip() for m in re.findall(r"<segment\b[^>]*>([^<]+)</segment>", text) if m.strip()]
