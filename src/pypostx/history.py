"""CSV post history, mode 0600."""

from __future__ import annotations

import csv
import logging
from pathlib import Path

from pypostx.jobs import Job
from pypostx.utils import ensure_dir, set_file_mode, utc_now_iso

logger = logging.getLogger("pypostx.history")

HEADER = [
    "date",
    "source",
    "archive_name",
    "password",
    "size",
    "groups",
    "article_count",
    "nzb_path",
    "status",
]


def _csv_safe(value: object) -> object:
    """Neutralize spreadsheet formula injection in exported text fields.

    History rows contain attacker-influenced release names; a cell starting
    with ``=``/``+``/``-``/``@`` executes as a formula when the CSV is opened
    in Excel or LibreOffice.
    """
    if not isinstance(value, str):
        return value
    if value[:1] in {"=", "+", "-", "@", "\t", "\r"}:
        return "'" + value
    return value


class HistoryWriter:
    def __init__(self, path: Path, mode: int = 0o600) -> None:
        self.path = path
        self.mode = mode
        self._ensure_header()

    def _ensure_header(self) -> None:
        ensure_dir(self.path.parent)
        if not self.path.exists() or self.path.stat().st_size == 0:
            with open(self.path, "w", encoding="utf-8", newline="") as fh:
                csv.writer(fh).writerow(HEADER)
            set_file_mode(self.path, self.mode)

    def append(self, job: Job) -> None:
        self._ensure_header()
        row = [
            utc_now_iso(),
            job.source_path,
            job.archive_name,
            job.archive_password,
            job.source_size,
            job.groups,
            job.article_count,
            job.nzb_path or "",
            job.state.value,
        ]
        with open(self.path, "a", encoding="utf-8", newline="") as fh:
            csv.writer(fh).writerow([_csv_safe(v) for v in row])
        set_file_mode(self.path, self.mode)
        logger.info("History appended for job %s", job.job_id)
