"""Article planning, header obfuscation, and payload assembly.

Inspired by ngPost’s obfuscation ideas; PyPostX implements its own workflow.
`article_size` is the raw byte length of one **NNTP article**. It is independent
of RAR_SIZE (RAR volumes) and PAR2_PCT (PAR2 redundancy).

When `obfuscate` is True, the yEnc `name=` field is a fresh random token per
article (no file extension). Indexers that group by yEnc filename cannot build
a collection; SABnzbd/NZBGet still assemble via NZB Message-IDs + NZB subjects.
"""

from __future__ import annotations

import math
import secrets
from dataclasses import dataclass
from pathlib import Path

from pypostx.config import Settings
from pypostx.jobs import ArticlePlan, ArticleStatus
from pypostx.utils import format_message_id, message_id_uuid, random_from_header, random_token
from pypostx.yenc import build_yenc_article_body


@dataclass
class BuiltArticle:
    plan: ArticlePlan
    headers: bytes
    body: bytes
    message_id: str
    yenc_file_name: str


def plan_articles_for_file(
    *,
    job_id: str,
    file_path: Path,
    file_index: int,
    file_count: int,
    start_index: int,
    article_size: int,
) -> list[ArticlePlan]:
    size = file_path.stat().st_size
    if size <= 0:
        return []
    part_total = max(1, math.ceil(size / article_size))
    plans: list[ArticlePlan] = []
    offset = 0
    part = 1
    idx = start_index
    while offset < size:
        chunk = min(article_size, size - offset)
        plans.append(
            ArticlePlan(
                job_id=job_id,
                article_index=idx,
                file_name=file_path.name,
                file_index=file_index,
                file_count=file_count,
                part=part,
                part_total=part_total,
                offset=offset,
                size=chunk,
                status=ArticleStatus.PENDING,
            )
        )
        offset += chunk
        part += 1
        idx += 1
    return plans


def plan_job_articles(
    *,
    job_id: str,
    files: list[Path],
    article_size: int,
) -> list[ArticlePlan]:
    plans: list[ArticlePlan] = []
    start = 1
    file_count = len(files)
    for i, path in enumerate(files, start=1):
        chunk = plan_articles_for_file(
            job_id=job_id,
            file_path=path,
            file_index=i,
            file_count=file_count,
            start_index=start,
            article_size=article_size,
        )
        plans.extend(chunk)
        start += len(chunk)
    return plans


def new_message_id(signature: str = "PyPostX") -> tuple[str, str]:
    uuid_part = message_id_uuid()
    return uuid_part, format_message_id(uuid_part, signature)


def resolve_from_header(
    *,
    obfuscate: bool,
    job_poster: str | None,
    length: int,
    signature: str,
) -> str:
    """Obfuscate → random From per article; else job From / GEN_FROM."""
    if obfuscate or not job_poster:
        return random_from_header(length, signature)
    return job_poster


def resolve_subject(
    *,
    obfuscate: bool,
    uuid_part: str,
    file_name: str,
    part: int,
    part_total: int,
) -> str:
    if obfuscate:
        return uuid_part
    # Strip CR/LF so a malicious filename cannot inject NNTP header lines.
    safe_name = file_name.replace("\r", "").replace("\n", "")
    return f'"{safe_name}" ({part}/{part_total})'


def resolve_yenc_file_name(
    *,
    obfuscate: bool,
    file_name: str,
    min_length: int,
    max_length: int,
) -> str:
    """Usenet yEnc `name=` value.

    With obfuscation: random alphanumeric string, **no extension**, unique per
    call. Without: the real archive filename (indexer-visible).
    """
    if not obfuscate:
        return file_name
    lo = min(min_length, max_length)
    hi = max(min_length, max_length)
    length = lo if lo == hi else secrets.randbelow(hi - lo + 1) + lo
    return random_token(length)


def build_headers(
    *,
    from_header: str,
    groups: str,
    subject: str,
    message_id: str,
) -> bytes:
    # Headers: From, Newsgroups, Subject, Message-ID, blank line.
    assert_header_value_safe("From", from_header)
    assert_header_value_safe("Newsgroups", groups)
    assert_header_value_safe("Subject", subject)
    assert_header_value_safe("Message-ID", message_id)
    text = (
        f"From: {from_header}\r\n"
        f"Newsgroups: {groups}\r\n"
        f"Subject: {subject}\r\n"
        f"Message-ID: <{message_id}>\r\n"
        "\r\n"
    )
    return text.encode("utf-8")


_FORBIDDEN_HEADER_CHARS = ("\r", "\n", "\x00")


def assert_header_value_safe(name: str, value: str) -> None:
    """Reject control characters that would start a new NNTP header line.

    A CR/LF inside e.g. the poster or the group list would let that value
    append headers of its own (``Control: cancel <...>`` among them), so this
    fails the article instead of sanitising silently.
    """
    for char in _FORBIDDEN_HEADER_CHARS:
        if char in value:
            raise ValueError(
                f"refusing to build article: {name} header contains a "
                f"control character ({char!r}) and could inject headers"
            )


def read_article_bytes(file_path: Path, plan: ArticlePlan) -> bytes:
    with open(file_path, "rb") as fh:
        fh.seek(plan.offset)
        data = fh.read(plan.size)
    if len(data) != plan.size:
        raise ValueError(f"data length {len(data)} != plan size {plan.size}")
    return data


def build_article(
    *,
    plan: ArticlePlan,
    file_path: Path,
    settings: Settings,
    job_poster: str | None,
) -> BuiltArticle:
    uuid_part, message_id = new_message_id(settings.msg_id_signature)
    from_header = resolve_from_header(
        obfuscate=settings.obfuscate,
        job_poster=job_poster,
        length=settings.from_local_length,
        signature=settings.msg_id_signature,
    )
    subject = resolve_subject(
        obfuscate=settings.obfuscate,
        uuid_part=uuid_part,
        file_name=plan.file_name,
        part=plan.part,
        part_total=plan.part_total,
    )
    yenc_name = resolve_yenc_file_name(
        obfuscate=settings.obfuscate,
        file_name=plan.file_name,
        min_length=settings.yenc_name_min_length,
        max_length=settings.yenc_name_max_length,
    )
    data = read_article_bytes(file_path, plan)
    file_size = file_path.stat().st_size
    body = build_yenc_article_body(
        data,
        part=plan.part,
        total=plan.part_total,
        file_size=file_size,
        file_name=yenc_name,
        begin=plan.offset + 1,
        end=plan.offset + plan.size,
        line_length=settings.yenc_line_length,
    )
    headers = build_headers(
        from_header=from_header,
        groups=settings.groups_csv,
        subject=subject,
        message_id=message_id,
    )
    plan.message_id = message_id
    return BuiltArticle(
        plan=plan,
        headers=headers,
        body=body,
        message_id=message_id,
        yenc_file_name=yenc_name,
    )
