"""PAR2 recovery generation (inspired by ngPost’s PAR2-after-RAR idea). Independent of RAR_SIZE.

PAR2_PCT (settings.par2_pct) is the redundancy of extra parity data computed
from the **finished RAR volume set**. It is not a second copy of the original
and it is not RAR volume splitting.

PAR2_PCT=0 or gen_par2=False skips PAR2 entirely.
"""

from __future__ import annotations

import logging
import os
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from pypostx.config import Settings
from pypostx.processes import run_process
from pypostx.progress import ProgressReporter, ProgressState
from pypostx.rar import list_payload_files
from pypostx.utils import scrub_secrets

logger = logging.getLogger("pypostx.par2")


class Par2Error(RuntimeError):
    pass


def is_parpar(par2_path: Path) -> bool:
    return "parpar" in par2_path.name.lower()


def check_par2_available(par2_path: Path) -> None:
    if not par2_path.is_file():
        raise Par2Error(f"PAR2 binary not found: {par2_path}")
    if not os.access(par2_path, os.X_OK):
        raise Par2Error(f"PAR2 binary not executable: {par2_path}")
    probe = ["-V"] if not is_parpar(par2_path) else ["--version"]
    try:
        proc = subprocess.run(
            [str(par2_path), *probe],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except OSError as exc:
        raise Par2Error(f"failed to execute PAR2: {exc}") from exc
    out = ((proc.stdout or "") + (proc.stderr or "")).strip() or "unknown"
    label = out.splitlines()[0] if out else "ok"
    logger.info("PAR2 available: %s (%s)", par2_path, label)


def build_par2_command(
    *,
    par2_path: Path,
    workspace: Path,
    archive_name: str,
    redundancy: int,
    memory_mb: int = 1024,
    quiet: bool = False,
    rar_files: Sequence[Path] | None = None,
) -> list[str]:
    """CLI for par2cmdline or parpar. Redundancy is PAR2_PCT only."""
    par2_out = workspace / f"{archive_name}.par2"
    if is_parpar(par2_path):
        cmd = [
            str(par2_path),
            "-o",
            str(par2_out),
            "-r",
            f"{int(redundancy)}%",
        ]
        if rar_files:
            cmd.extend(str(p) for p in rar_files)
        else:
            cmd.extend(["-R", str(workspace)])
        return cmd
    cmd = [
        str(par2_path),
        "c",
        "-l",
        f"-m{memory_mb}",
        f"-r{int(redundancy)}",
    ]
    if quiet:
        cmd.append("-q")
    cmd.append(str(par2_out))
    if rar_files:
        cmd.extend(str(p) for p in rar_files)
    return cmd


def generate_par2(
    *,
    settings: Settings,
    workspace: Path,
    archive_name: str,
    on_progress: Callable[[ProgressState], None] | None = None,
) -> list[Path]:
    if not settings.par2_enabled:
        logger.info("PAR2 skipped (PAR2_PCT=%s gen_par2=%s)", settings.par2_pct, settings.gen_par2)
        return []

    check_par2_available(settings.par2_path)
    if not workspace.is_dir():
        raise Par2Error(f"workspace missing: {workspace}")
    if not os.access(workspace, os.W_OK):
        raise Par2Error(f"workspace not writable: {workspace}")

    rar_files = list_payload_files(workspace, archive_name)
    if not rar_files:
        raise Par2Error(f"no payload files for PAR2 in {workspace}")

    for stale in workspace.glob(f"{archive_name}*.par2"):
        try:
            stale.unlink()
            logger.info("Removed stale PAR2 artifact: %s", stale.name)
        except OSError as exc:
            logger.warning("Could not remove stale PAR2 %s: %s", stale, exc)

    cmd = build_par2_command(
        par2_path=settings.par2_path,
        workspace=workspace,
        archive_name=archive_name,
        redundancy=settings.par2_pct,
        memory_mb=settings.par2_memory_mb,
        quiet=False,
        rar_files=rar_files,
    )
    logged = " ".join(cmd[: -len(rar_files)] + ["<rar-volumes>"]) if rar_files else " ".join(cmd)
    logger.info(
        "Generating PAR2 recovery (PAR2_PCT=%s%% of RAR set, not a second original): %s",
        settings.par2_pct,
        logged,
    )

    reporter = ProgressReporter("PAR2", on_update=on_progress, log=logger)
    payload_bytes = sum(p.stat().st_size for p in rar_files)
    # Recovery volume set is roughly redundancy% of the payload (par2cmdline -rN).
    expected_par2_bytes = max(1, int(payload_bytes * (settings.par2_pct / 100.0)))

    def _par2_written() -> int:
        return sum(
            p.stat().st_size
            for p in workspace.glob(f"{archive_name}*.par2")
            if p.is_file()
        )

    def _on_chunk(token: str) -> None:
        reporter.consume_par2(token)

    def _on_poll() -> None:
        written = _par2_written()
        if written <= 0:
            return
        phase = reporter.state.phase
        # Writing recovery: percent + ETA from measured .par2 growth.
        if phase.lower().startswith("writ") or reporter.state.percent >= 49.0:
            reporter.update_bytes(
                written,
                expected_par2_bytes,
                phase="Writing recovery",
                map_start=50.0,
            )
    try:
        returncode, output = run_process(
            cmd,
            cwd=workspace,
            on_chunk=_on_chunk,
            on_poll=_on_poll,
        )
    except OSError as exc:
        reporter.finish(ok=False)
        raise Par2Error(f"PAR2 execution failed: {exc}") from exc
    except Exception:
        reporter.finish(ok=False)
        raise

    combined = scrub_secrets(output)
    if returncode != 0:
        reporter.finish(ok=False)
        raise Par2Error(f"PAR2 failed exit={returncode} output={combined[-2000:]}")

    reporter.finish(ok=True)
    created = validate_par2_set(workspace, archive_name, rar_files, settings.par2_path)
    logger.info("PAR2 created and verified: %s files over %s payload file(s)", len(created), len(rar_files))
    return created


def validate_par2_set(
    workspace: Path,
    archive_name: str,
    rar_files: Sequence[Path],
    par2_path: Path,
) -> list[Path]:
    created = sorted(p for p in workspace.glob(f"{archive_name}*.par2") if p.is_file() and p.stat().st_size > 0)
    if not created:
        raise Par2Error("PAR2 finished but no .par2 files found")
    main = workspace / f"{archive_name}.par2"
    if not main.is_file() or main.stat().st_size <= 0:
        raise Par2Error(f"main PAR2 missing or empty: {main}")
    for rar in rar_files:
        if not rar.is_file() or rar.stat().st_size <= 0:
            raise Par2Error(f"RAR volume changed or missing after PAR2: {rar}")
    if is_parpar(par2_path):
        return created
    verify_cmd = [str(par2_path), "v", str(main)]
    logger.info("Verifying PAR2 against RAR set: par2 v %s", main.name)
    try:
        returncode, output = run_process(verify_cmd, cwd=workspace)
    except OSError as exc:
        raise Par2Error(f"PAR2 verify execution failed: {exc}") from exc
    if returncode != 0:
        raise Par2Error(f"PAR2 verify failed exit={returncode} output={scrub_secrets(output)[-2000:]}")
    return created
