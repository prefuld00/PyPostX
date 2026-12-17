"""Logging setup with rotation and secret scrubbing."""

from __future__ import annotations

import logging
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Iterable

from pypostx.utils import ensure_dir, scrub_secrets

_RUNTIME_SECRETS: list[str] = []
_RUNTIME_LOCK = threading.Lock()


def register_secret(secret: str | None) -> None:
    """Add a runtime secret (e.g. archive password) to the global scrub list."""
    if not secret:
        return
    with _RUNTIME_LOCK:
        if secret not in _RUNTIME_SECRETS:
            _RUNTIME_SECRETS.append(secret)


def clear_runtime_secrets_for_tests() -> None:
    with _RUNTIME_LOCK:
        _RUNTIME_SECRETS.clear()


class SecretFilter(logging.Filter):
    def __init__(self, extra_secrets: Iterable[str] | None = None) -> None:
        super().__init__()
        self._extras = [s for s in (extra_secrets or []) if s]

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            with _RUNTIME_LOCK:
                runtime = list(_RUNTIME_SECRETS)
            extras = self._extras + runtime
            msg = record.getMessage()
            record.msg = scrub_secrets(str(msg), extras)
            record.args = ()
            if record.exc_text:
                record.exc_text = scrub_secrets(record.exc_text, extras)
        except Exception:
            # Fail closed on the message text if scrubbing blows up.
            try:
                record.msg = "[log scrubbing error]"
                record.args = ()
            except Exception:
                pass
        return True


class ConsoleHandler(logging.StreamHandler):
    """Stdout handler that yields the live progress bar so logs stay on their own line."""

    def emit(self, record: logging.LogRecord) -> None:
        from pypostx.progress import pause_bar_for_log, resume_bar_after_log

        try:
            pause_bar_for_log(self.stream)
            super().emit(record)
        except Exception:
            self.handleError(record)
        finally:
            try:
                resume_bar_after_log()
            except Exception:
                pass


class SafeRotatingFileHandler(RotatingFileHandler):
    """Rotating file handler that never raises into the app (e.g. disk full)."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            super().emit(record)
        except Exception:
            self.handleError(record)


def resolve_log_level(*, log_level: str = "WARNING", full_debug: bool = False) -> int:
    """Map config/CLI to a logging level. --fulldebug always wins."""
    if full_debug:
        return logging.DEBUG
    name = str(log_level or "WARNING").strip().upper()
    mapping = {
        "DEBUG": logging.DEBUG,
        "INFO": logging.INFO,
        "WARNING": logging.WARNING,
        "WARN": logging.WARNING,
        "ERROR": logging.ERROR,
    }
    return mapping.get(name, logging.WARNING)


def setup_logging(
    log_path: Path,
    *,
    full_debug: bool = False,
    log_level: str = "WARNING",
    max_bytes: int = 10485760,
    backup_count: int = 10,
    extra_secrets: Iterable[str] | None = None,
) -> logging.Logger:
    ensure_dir(log_path.parent)
    level = resolve_log_level(log_level=log_level, full_debug=full_debug)
    # Keep the root logger quiet so third-party / stray records do not bypass us.
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.CRITICAL)
    logger = logging.getLogger("pypostx")
    logger.handlers.clear()
    logger.setLevel(level)
    logger.propagate = False
    fmt = logging.Formatter(
        "%(asctime)s %(levelname)s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    secret_filter = SecretFilter(extra_secrets)
    # Never let a full disk in the log path crash the bot via logging.
    logging.raiseExceptions = False
    fh = SafeRotatingFileHandler(
        log_path,
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    fh.setLevel(level)
    fh.setFormatter(fmt)
    fh.addFilter(secret_filter)
    logger.addHandler(fh)
    sh = ConsoleHandler(sys.stdout)
    sh.setLevel(level)
    sh.setFormatter(fmt)
    sh.addFilter(secret_filter)
    logger.addHandler(sh)
    return logger


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
