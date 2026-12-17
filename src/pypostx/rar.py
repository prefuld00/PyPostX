"""RAR archive creation (inspired by ngPost’s RAR prep ideas). Independent of PAR2_PCT and article_size.

RAR_SIZE (settings.rar_size) is the only switch that splits the archive into
multiple **RAR volumes** (`-vNm`). That is not Usenet article segmentation.
`article_size` later splits each finished volume into NNTP articles.
"""

from __future__ import annotations

import logging
import os
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from pypostx.config import Settings
from pypostx.processes import run_process
from pypostx.progress import ProgressReporter, ProgressState, parse_rar_percent
from pypostx.utils import assert_tree_without_symlinks, scrub_secrets

logger = logging.getLogger("pypostx.rar")


class RarError(RuntimeError):
    pass


def password_stdin(password: str) -> bytes | None:
    """Password bytes for ``rar``'s prompt, or None when no password is used.

    ``rar`` reads the password from stdin whenever ``-hp`` is given without a
    value, which keeps it out of ``argv`` (``/proc/<pid>/cmdline`` is readable
    by every local user).
    """
    if not password:
        return None
    return (password + "\n").encode("utf-8")


def assert_password_not_in_argv(cmd: Sequence[str], password: str) -> None:
    """Fail closed if a password would be visible in the process arguments."""
    if not password:
        return
    for arg in cmd:
        if password in arg:
            raise RarError(
                "refusing to run rar: password would be visible in process "
                "arguments (use -hp without a value and stdin)"
            )


@dataclass(frozen=True)
class RarSet:
    """On-disk RAR volume set produced by `/usr/bin/rar`.

    One volume (RAR_SIZE=0) or several `*.partN.rar` / `.rNN` volumes.
    This is **not** a list of Usenet articles.
    """

    archive_name: str
    volumes: tuple[Path, ...]

    @property
    def primary(self) -> Path:
        if not self.volumes:
            raise RarError("RAR set has no volumes")
        return self.volumes[0]


def check_rar_available(rar_path: Path) -> None:
    if not rar_path.is_file():
        raise RarError(f"RAR binary not found: {rar_path}")
    if not os.access(rar_path, os.X_OK):
        raise RarError(f"RAR binary not executable: {rar_path}")
    try:
        proc = subprocess.run(
            [str(rar_path), "-cfg-"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise RarError(f"failed to execute RAR: {exc}") from exc
    combined = (proc.stdout or "") + (proc.stderr or "")
    if "RAR" not in combined.upper() and "Alexander Roshal" not in combined:
        logger.debug("Unexpected RAR probe output (exit %s)", proc.returncode)


def list_payload_files(workspace: Path, archive_name: str) -> list[Path]:
    """RAR volumes if present, otherwise non-PAR2 payload files (compress=False)."""
    volumes = list_rar_volumes(workspace, archive_name)
    if volumes:
        return volumes
    if not workspace.is_dir():
        return []
    return sorted(
        p
        for p in workspace.iterdir()
        if p.is_file() and not p.is_symlink() and p.suffix.lower() != ".par2" and p.stat().st_size > 0
    )


def list_rar_volumes(workspace: Path, archive_name: str) -> list[Path]:
    """Return finished RAR volumes for this archive name, in upload order."""
    if not workspace.is_dir():
        return []
    candidates: list[Path] = []
    candidates.extend(sorted(workspace.glob(f"{archive_name}.part*.rar")))
    single = workspace / f"{archive_name}.rar"
    if single.is_file():
        candidates.append(single)
    candidates.extend(sorted(workspace.glob(f"{archive_name}.r[0-9][0-9]")))
    seen: set[Path] = set()
    out: list[Path] = []
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        if path.is_file() and not path.is_symlink() and path.stat().st_size > 0:
            seen.add(resolved)
            out.append(path)
    return out


def build_rar_command(
    *,
    rar_path: Path,
    archive_path: Path,
    source: Path,
    password: str,
    extra_options: tuple[str, ...] = ("-ep1", "-m0"),
    volume_size_mb: int = 0,
    no_root_folder: bool = True,
) -> list[str]:
    """Build rar argv for encrypted store archives.

    Inspired by ngPost ``PostingJob::_compressFiles`` / ``RAR_NO_ROOT_FOLDER``:
    for a **single directory**, append ``/`` so ``-ep1`` stores paths relative
    to that folder (``file.mp3``), not ``FolderName/file.mp3``. After SABnzbd
    extracts into ``<nzb-basename>/``, SFV basenames resolve next to the payload
    (``cksfv -g``).

    Credit: https://github.com/mbruel/ngPost ``src/PostingJob.cpp``

    The password is never part of argv: ``-hp`` is passed without a value and
    the secret goes to rar's stdin (see ``password_stdin``). ``-cfg-`` blocks
    switches injected through ``~/.rarrc`` or the ``RAR`` environment variable.
    """
    args = [str(rar_path), "a"]
    for opt in extra_options:
        if opt and opt not in args:
            args.append(opt)
    if "-idp" not in args:
        args.append("-idp")
    if "-cfg-" not in args:
        args.append("-cfg-")
    if "-ol" not in args:
        # Store links as links. The source tree is checked for symlinks before
        # packing; this is the second layer in case one appears in between.
        args.append("-ol")
    if password:
        args.append("-hp")
    if volume_size_mb > 0:
        args.append(f"-v{int(volume_size_mb)}m")
    args.append(str(archive_path))
    # Recurse when the source is a directory (same idea as ngPost -r after dirs).
    if source.is_dir():
        path = str(source.resolve())
        if no_root_folder:
            path = path + os.sep
        args.append(path)
        if "-r" not in args:
            args.append("-r")
    else:
        args.append(str(source))
    return args


def list_rar_members(
    rar_path: Path,
    archive_path: Path,
    password: str,
    *,
    volumes: Sequence[Path] | None = None,
) -> list[str]:
    """Bare member paths from ``rar vb`` (layout / SFV checks).

    RAR 5+ **multi-volume** archives do not expose the full member list from
    volume 1 alone: ``rar vb archive.part01.rar`` only shows files whose
    headers start in that volume. Pass every volume (``RarSet.volumes``) so
    members are aggregated across the set — otherwise scene SFV gates falsely
    fail for files that only appear from later volumes (e.g. ``*.r00``).
    """
    paths = list(volumes) if volumes else [archive_path]
    if not paths:
        raise RarError("no RAR volumes to list members from")
    seen: set[str] = set()
    members: list[str] = []
    for volume in paths:
        for name in _list_rar_members_one(rar_path, volume, password):
            if name not in seen:
                seen.add(name)
                members.append(name)
    return members


def _list_rar_members_one(rar_path: Path, archive_path: Path, password: str) -> list[str]:
    volume = archive_path.resolve()
    cmd = [str(rar_path), "vb"]
    if password:
        cmd.append("-hp")
    cmd.extend(["-idp", "-cfg-", str(volume)])
    assert_password_not_in_argv(cmd, password)
    try:
        # stderr carries rar's password prompt; keep it out of the member list.
        returncode, output = run_process(
            cmd,
            cwd=volume.parent,
            stdin_data=password_stdin(password),
            merge_stderr=False,
        )
    except OSError as exc:
        raise RarError(f"RAR list execution failed: {exc}") from exc
    if returncode != 0:
        err = scrub_secrets(output, [password])
        raise RarError(f"RAR list failed exit={returncode}: {err[-2000:]}")
    members: list[str] = []
    for line in output.splitlines():
        name = line.strip().replace("\\", "/")
        if name and name != volume.name:
            members.append(name)
    return members


def assert_rar_folder_layout(
    members: Sequence[str],
    *,
    source_name: str,
    no_root_folder: bool,
) -> None:
    """Fail closed if RAR member paths disagree with ``rar_no_root_folder``.

    With ``no_root_folder=True`` (inspired by ngPost ``RAR_NO_ROOT_FOLDER``), members must
    not be wrapped as ``SourceName/...`` — that double-nests under the NZB
    basename and breaks scene SFV paths after download.
    """
    if not members:
        raise RarError("RAR archive has no file members")
    prefix = source_name.rstrip("/") + "/"
    wrapped = [
        m
        for m in members
        if m == source_name or m.startswith(prefix)
    ]
    if no_root_folder:
        if wrapped:
            sample = ", ".join(wrapped[:5])
            raise RarError(
                "RAR still contains root folder "
                f"{source_name!r} in members ({sample}); "
                "enable rar_no_root_folder so "
                "SFV basenames survive NZB-named extract"
            )
    elif not wrapped:
        raise RarError(
            f"RAR expected root folder {source_name!r} in members "
            "(rar_no_root_folder=False) but paths are flat"
        )


def parse_sfv_entry_names(sfv_path: Path) -> list[str]:
    """Return payload filenames listed in a scene ``.sfv`` (basename form)."""
    try:
        text = sfv_path.read_bytes().decode("latin-1", errors="replace")
    except OSError as exc:
        raise RarError(f"cannot read SFV {sfv_path}: {exc}") from exc
    names: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(";"):
            continue
        parts = line.rsplit(None, 1)
        if len(parts) != 2:
            continue
        name, crc = parts
        if len(crc) != 8:
            continue
        try:
            int(crc, 16)
        except ValueError:
            continue
        # SFV paths are almost always basenames; normalize either way.
        base = Path(name.replace("\\", "/")).name
        if base:
            names.append(base)
    return names


def assert_sfv_basenames_packed(
    members: Sequence[str],
    *,
    source: Path,
    no_root_folder: bool,
) -> None:
    """Ensure every SFV-listed file is a RAR member where ``cksfv -g`` expects it.

    After SABnzbd extracts into ``<nzb-basename>/``, ``cksfv -g ./Rel/00-….sfv``
    resolves basenames next to the SFV. With ``rar_no_root_folder`` those members
    must be flat (``01-….mp3``), not ``Rel/01-….mp3``.
    """
    if not source.is_dir():
        return
    member_set = {m.replace("\\", "/") for m in members}
    member_bases = {Path(m).name for m in member_set}
    for sfv in sorted(source.glob("*.sfv")):
        if not sfv.is_file() or sfv.is_symlink():
            continue
        for base in parse_sfv_entry_names(sfv):
            if no_root_folder:
                if base not in member_set:
                    raise RarError(
                        f"SFV {sfv.name} lists {base!r} but RAR has no flat "
                        f"member (rar_no_root_folder=True); cksfv -g would fail "
                        f"after NZB-named extract. Members sample: "
                        f"{sorted(member_set)[:8]}"
                    )
            elif base not in member_bases:
                raise RarError(
                    f"SFV {sfv.name} lists {base!r} but it is missing from RAR "
                    f"members"
                )


def _safe_cmd_for_log(cmd: Sequence[str], password: str) -> str:
    return scrub_secrets(" ".join(cmd), extra_secrets=[password])


def create_encrypted_rar(
    *,
    settings: Settings,
    workspace: Path,
    archive_name: str,
    source: Path,
    password: str,
    on_progress: Callable[[ProgressState], None] | None = None,
) -> RarSet:
    check_rar_available(settings.rar_path)
    if source.is_symlink() or not (source.is_file() or source.is_dir()):
        raise RarError(f"source is not a regular file or directory: {source}")
    # rar follows symlinks and packs the target's content, so a link inside a
    # watched folder would upload whatever the bot can read.
    try:
        assert_tree_without_symlinks(source, what="RAR source")
    except OSError as exc:
        raise RarError(str(exc)) from exc

    existing = list_rar_volumes(workspace, archive_name)
    if existing:
        logger.info("RAR already present, verifying %s volume(s)", len(existing))
        rar_set = RarSet(archive_name=archive_name, volumes=tuple(existing))
        validate_rar_set(settings.rar_path, rar_set, password)
        if source.is_dir():
            members = list_rar_members(
                settings.rar_path,
                rar_set.primary,
                password,
                volumes=rar_set.volumes,
            )
            assert_rar_folder_layout(
                members,
                source_name=source.name,
                no_root_folder=settings.rar_no_root_folder,
            )
            assert_sfv_basenames_packed(
                members,
                source=source,
                no_root_folder=settings.rar_no_root_folder,
            )
        return rar_set

    archive_path = workspace / f"{archive_name}.rar"
    cmd = build_rar_command(
        rar_path=settings.rar_path,
        archive_path=archive_path,
        source=source,
        password=password,
        extra_options=settings.rar_extra_options,
        volume_size_mb=settings.rar_size,
        no_root_folder=settings.rar_no_root_folder,
    )
    logger.info(
        "Creating RAR (RAR_SIZE=%s MB, rar_no_root_folder=%s): %s",
        settings.rar_size,
        settings.rar_no_root_folder,
        _safe_cmd_for_log(cmd, password),
    )
    reporter = ProgressReporter("RAR", on_update=on_progress, log=logger)
    if source.is_dir():
        from pypostx.monitor import source_tree_stats

        source_size = max(1, source_tree_stats(source)[0])
    else:
        source_size = max(1, source.stat().st_size)

    def _on_chunk(token: str) -> None:
        parsed = parse_rar_percent(token)
        if parsed is not None:
            reporter.update(parsed, "compressing")

    def _on_poll() -> None:
        total = sum(p.stat().st_size for p in list_rar_volumes(workspace, archive_name))
        if total <= 0:
            return
        # Volume growth → remaining time from measured write rate.
        reporter.update_bytes(total, source_size, phase="writing")
    assert_password_not_in_argv(cmd, password)
    try:
        returncode, stdout = run_process(
            cmd,
            cwd=workspace,
            on_chunk=_on_chunk,
            on_poll=_on_poll,
            stdin_data=password_stdin(password),
        )
    except OSError as exc:
        reporter.finish(ok=False)
        raise RarError(f"RAR execution failed: {exc}") from exc
    except Exception:
        reporter.finish(ok=False)
        raise

    stdout = scrub_secrets(stdout, [password])
    if returncode != 0:
        reporter.finish(ok=False)
        raise RarError(f"RAR failed exit={returncode} stdout={stdout[-2000:]}")

    reporter.finish(ok=True)
    volumes = list_rar_volumes(workspace, archive_name)
    if not volumes:
        raise RarError(f"RAR finished but no volume files found in {workspace}")
    rar_set = RarSet(archive_name=archive_name, volumes=tuple(volumes))
    validate_rar_set(settings.rar_path, rar_set, password)
    if source.is_dir():
        members = list_rar_members(
            settings.rar_path,
            rar_set.primary,
            password,
            volumes=rar_set.volumes,
        )
        assert_rar_folder_layout(
            members,
            source_name=source.name,
            no_root_folder=settings.rar_no_root_folder,
        )
        assert_sfv_basenames_packed(
            members,
            source=source,
            no_root_folder=settings.rar_no_root_folder,
        )
        logger.info(
            "RAR folder layout OK (rar_no_root_folder=%s, %s member(s), SFV basenames packed)",
            settings.rar_no_root_folder,
            len(members),
        )
    logger.info(
        "RAR created and verified: %s volume(s), %s bytes",
        len(rar_set.volumes),
        sum(p.stat().st_size for p in rar_set.volumes),
    )
    return rar_set


def validate_rar_set(rar_path: Path, rar_set: RarSet, password: str) -> None:
    """Confirm every volume exists/is readable, then `rar t` the set."""
    if not rar_set.volumes:
        raise RarError("no RAR volumes to validate")
    for volume in rar_set.volumes:
        if not volume.is_file() or volume.is_symlink():
            raise RarError(f"RAR volume missing or not a regular file: {volume}")
        if volume.stat().st_size <= 0:
            raise RarError(f"RAR volume empty: {volume}")
        if not os.access(volume, os.R_OK):
            raise RarError(f"RAR volume not readable: {volume}")
    verify_rar(rar_path, rar_set.primary, password)


def verify_rar(rar_path: Path, archive_path: Path, password: str) -> None:
    """Run `rar t` (with `-hp` only when a password is set)."""
    cmd = [str(rar_path), "t"]
    if password:
        cmd.append("-hp")
    cmd.extend(["-idp", "-cfg-", str(archive_path)])
    assert_password_not_in_argv(cmd, password)
    logger.info("Testing RAR archive: %s", _safe_cmd_for_log(cmd, password))
    try:
        returncode, output = run_process(
            cmd,
            cwd=archive_path.parent,
            stdin_data=password_stdin(password),
        )
    except OSError as exc:
        raise RarError(f"RAR test execution failed: {exc}") from exc
    if returncode != 0:
        err = scrub_secrets(output, [password])
        raise RarError(f"RAR test failed exit={returncode}: {err[-2000:]}")


def extract_rar(
    rar_path: Path,
    archive_path: Path,
    password: str,
    dest_dir: Path,
) -> Path:
    """Extract for end-to-end restore tests."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    cmd = [str(rar_path), "x", "-o+"]
    if password:
        cmd.append("-hp")
    cmd.extend(["-idp", "-cfg-", str(archive_path), str(dest_dir) + "/"])
    assert_password_not_in_argv(cmd, password)
    returncode, output = run_process(
        cmd,
        cwd=dest_dir,
        stdin_data=password_stdin(password),
    )
    if returncode != 0:
        err = scrub_secrets(output, [password])
        raise RarError(f"RAR extract failed: {err[-2000:]}")
    files = [p for p in dest_dir.rglob("*") if p.is_file()]
    if not files:
        raise RarError("RAR extract produced no files")
    return files[0]
