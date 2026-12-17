"""Per-job isolated workspace management and orphan detection."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from pypostx.database import Database
from pypostx.jobs import Job
from pypostx.rar import list_payload_files, list_rar_volumes
from pypostx.utils import (
    assert_tree_without_symlinks,
    ensure_dir,
    is_under,
    safe_rmtree,
    validate_archive_name,
)

logger = logging.getLogger("pypostx.workspace")


class WorkspaceError(RuntimeError):
    pass


class WorkspaceManager:
    def __init__(self, tmp_dir: Path, db: Database) -> None:
        self.tmp_dir = tmp_dir
        self.db = db
        ensure_dir(tmp_dir, mode=0o700)

    def path_for(self, archive_name: str) -> Path:
        name = validate_archive_name(archive_name)
        path = (self.tmp_dir / name).resolve()
        parent = self.tmp_dir.resolve()
        if path != parent and not is_under(path, parent):
            raise WorkspaceError(f"workspace path escapes tmp_dir: {archive_name}")
        return self.tmp_dir / name

    def create(self, archive_name: str) -> Path:
        path = self.path_for(archive_name)
        ensure_dir(path, mode=0o700)
        resolved = path.resolve()
        if not is_under(resolved, self.tmp_dir) and resolved != self.tmp_dir.resolve():
            raise WorkspaceError(f"workspace path escapes tmp_dir: {archive_name}")
        return path

    def stage_source(self, archive_name: str, source: Path) -> Path:
        """Copy the original file or folder tree into the workspace (compress=False)."""
        if source.is_symlink():
            raise WorkspaceError(f"refusing symlink source: {source}")
        try:
            assert_tree_without_symlinks(source, what="staged source")
        except OSError as exc:
            raise WorkspaceError(str(exc)) from exc
        ws = self.create(archive_name)
        if source.is_dir():
            dest = ws / source.name
            if dest.exists():
                safe_rmtree(dest, expected_parent=ws)
            # symlinks=True: never dereference a link into real content, even
            # if one appears between the check above and the copy (TOCTOU).
            shutil.copytree(source, dest, symlinks=True, ignore_dangling_symlinks=True)
            return dest
        if not source.is_file():
            raise WorkspaceError(f"source is not a regular file or directory: {source}")
        dest = ws / source.name
        if dest.exists() and dest.stat().st_size == source.stat().st_size:
            return dest
        shutil.copy2(source, dest)
        return dest

    def bind_existing(self, archive_name: str) -> Path:
        path = self.path_for(archive_name)
        if not path.is_dir():
            raise WorkspaceError(f"workspace missing: {path}")
        return path

    def list_files(self, archive_name: str) -> list[Path]:
        path = self.path_for(archive_name)
        if not path.is_dir():
            return []
        return sorted(p for p in path.iterdir() if p.is_file() and not p.is_symlink())

    def list_upload_files(self, archive_name: str) -> list[Path]:
        """Payload first (RAR volumes or raw files), then main .par2, then .vol*.par2."""
        files = self.list_files(archive_name)
        payload = [p for p in files if p.suffix.lower() != ".par2"]
        rars = [p for p in payload if p.suffix.lower() == ".rar"]
        others = [p for p in payload if p.suffix.lower() != ".rar"]
        par2_all = [p for p in files if p.suffix.lower() == ".par2"]
        main_par2 = [p for p in par2_all if ".vol" not in p.name.lower()]
        vol_par2 = [p for p in par2_all if ".vol" in p.name.lower()]
        return rars + others + main_par2 + vol_par2

    def validate_rar(self, archive_name: str) -> bool:
        rars = list_rar_volumes(self.path_for(archive_name), archive_name)
        return any(p.is_file() and p.stat().st_size > 0 for p in rars)

    def has_payload(self, archive_name: str) -> bool:
        return bool(list_payload_files(self.path_for(archive_name), archive_name))

    def has_par2(self, archive_name: str) -> bool:
        main = self.path_for(archive_name) / f"{archive_name}.par2"
        return main.is_file() and main.stat().st_size > 0

    def cleanup(self, archive_name: str) -> None:
        path = self.path_for(archive_name)
        if path.exists():
            safe_rmtree(path, expected_parent=self.tmp_dir)
            logger.info("Workspace removed: %s", archive_name)

    def scan_orphans(self, known_jobs: list[Job]) -> list[Path]:
        ensure_dir(self.tmp_dir, mode=0o700)
        known = {j.archive_name for j in known_jobs if j.archive_name}
        known_paths = {Path(j.workspace).resolve() for j in known_jobs if j.workspace}
        orphans: list[Path] = []
        for child in sorted(self.tmp_dir.iterdir()):
            if not child.is_dir() or child.is_symlink():
                continue
            if child.name in known:
                continue
            if child.resolve() in known_paths:
                continue
            orphans.append(child)
            self.db.mark_orphan(str(child), "QUARANTINED", "unbound workspace directory")
            logger.warning("Orphan workspace quarantined (not deleted): %s", child)
        return orphans
