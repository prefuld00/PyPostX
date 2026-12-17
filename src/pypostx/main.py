"""CLI entrypoint: ./pypostx [--version|--status|--fulldebug]."""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

from pypostx import __version__
from pypostx.conf_loader import load_settings
from pypostx.config import Settings
from pypostx.logging_setup import setup_logging
from pypostx.processes import kill_all_processes, request_shutdown
from pypostx.scheduler import BotEngine
from pypostx.state import InstanceLock, InstanceLockError
from pypostx.utils import ensure_runtime_dirs, scrub_secrets

_FORCE_EXIT_SEC = 8.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pypostx", description="24/7 Usenet upload bot")
    parser.add_argument("--version", action="store_true", help="print version and exit")
    parser.add_argument("--status", action="store_true", help="print local status and exit")
    parser.add_argument("--fulldebug", action="store_true", help="enable verbose debug logging")
    parser.add_argument(
        "--conf",
        type=Path,
        default=None,
        help="path to PyPostX.conf (default: search project / cwd / ~/.config/pypostx/)",
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=None,
        help="working directory for tmp/data/logs (default: from conf or project root)",
    )
    return parser


def print_status(settings: Settings) -> int:
    path = settings.status_path
    if not path.is_file():
        print("PyPostX status unavailable (bot not running or no status file).", file=sys.stderr)
        return 1
    data = json.loads(path.read_text(encoding="utf-8"))
    for secret_key in ("nntp_pass", "password", "archive_password"):
        data.pop(secret_key, None)
    print(f"PyPostX {data.get('version', settings.version)}")
    print(f"Bot State: {data.get('health')}")
    print(f"Uptime: {data.get('uptime_sec')}s")
    print(f"Jobs queued: {data.get('jobs_queued')}")
    print(f"Jobs active: {data.get('jobs_active')}")
    print(f"Jobs completed: {data.get('jobs_completed')}")
    print(f"Jobs failed: {data.get('jobs_failed')}")
    print(f"Connections: {data.get('connections_healthy')} / {data.get('connections_total')}")
    print(f"Upload B/s: {data.get('upload_bytes_per_sec')}")
    print(f"Current job: {data.get('current_job_id')}")
    print(f"Current article: {data.get('current_article')}")
    if data.get("prep_percent") is not None:
        print(f"Prep: {data.get('prep_percent')}% phase={data.get('prep_phase')} eta={data.get('prep_eta_sec')}s")
    print(f"Free disk: {data.get('free_disk_bytes')}")
    print(f"Last successful article: {data.get('last_successful_article_at')}")
    print(f"Last error: {data.get('last_error')}")
    return 0


def _write_interrupt(message: str) -> None:
    try:
        os.write(sys.stderr.fileno(), f"\n{message}\n".encode("utf-8", "replace"))
    except OSError:
        pass


def run_bot(settings: Settings) -> int:
    if not str(settings.nntp_user).strip() or not str(settings.nntp_pass).strip():
        print(
            "NNTP credentials missing. Set nntp_user / nntp_pass in PyPostX.conf "
            "(copy PyPostX.conf.example).",
            file=sys.stderr,
        )
        return 2
    ensure_runtime_dirs(settings)
    setup_logging(
        settings.log_path,
        full_debug=settings.full_debug,
        log_level=settings.log_level,
        max_bytes=settings.log_max_bytes,
        backup_count=settings.log_backup_count,
        extra_secrets=[settings.nntp_pass, *settings.newznab_apikeys()],
    )
    if settings.newznab_enabled:
        from pypostx.logging_setup import register_secret

        for key in settings.newznab_apikeys():
            register_secret(key)
    lock = InstanceLock(settings.lock_path)
    try:
        lock.acquire()
    except InstanceLockError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    engine = BotEngine(settings)
    stopping = {"requested": False, "forced": False, "signum": signal.SIGINT}

    def _force_exit(code: int) -> None:
        def _boom() -> None:
            time.sleep(_FORCE_EXIT_SEC)
            kill_all_processes()
            os._exit(code)

        threading.Thread(target=_boom, name="force-exit", daemon=True).start()

    def _handle(signum: int, _frame: object) -> None:
        stopping["signum"] = signum
        if stopping["forced"]:
            os._exit(128 + signum)
        if stopping["requested"]:
            stopping["forced"] = True
            _write_interrupt("PyPostX: second interrupt, exiting now")
            kill_all_processes()
            os._exit(128 + signum)
        stopping["requested"] = True
        _write_interrupt("PyPostX: stopping (Ctrl+C / SIGTERM)")
        request_shutdown()
        engine._stop.set()
        _force_exit(128 + signum)

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)
    try:
        engine.start()
        while not engine._stop.is_set():
            engine._stop.wait(timeout=0.5)
    finally:
        request_shutdown()
        try:
            engine.stop()
        except Exception:
            pass
        lock.release()
    if stopping["requested"]:
        return 128 + int(stopping["signum"])
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        # --version does not need a conf file
        if args.version:
            print(f"PyPostX {__version__}")
            return 0
        settings = load_settings(args.conf)
    except (FileNotFoundError, ValueError, OSError) as exc:
        # Startup errors are printed before logging (and its scrubbing) exists.
        print(scrub_secrets(str(exc)), file=sys.stderr)
        return 2
    if args.work_dir is not None:
        settings = settings.with_work_dir(args.work_dir.resolve())
    if args.fulldebug:
        settings = replace(settings, full_debug=True)
    if args.status:
        return print_status(settings)
    return run_bot(settings)


if __name__ == "__main__":
    raise SystemExit(main())
