"""Shared helpers: randomness, paths, disk space, safe delete, secrets scrubbing."""

from __future__ import annotations

import errno
import os
import re
import secrets
import shutil
import tempfile
import time
from pathlib import Path
from typing import Callable, Iterable

from pypostx.config import MSG_ID_SIGNATURE, RANDOM_ALPHABET, Settings

REDACTED = "[REDACTED]"

# Key names whose value must never reach a log, stdout, or an exception.
_SECRET_KEYWORDS = (
    r"(?:passwords?|passwd|pass|pwd|secrets?|tokens?|api[_-]?keys?|"
    r"api[_-]?tokens?|auth[_-]?tokens?|authorization|credentials?|creds|bearer)"
)

# Each pattern keeps the key (group "head") and redacts the value (group "val").
# Order matters: the specific shapes run first, otherwise the generic key=value
# rule would redact the auth scheme ("Bearer") and leave the token readable.
_SECRET_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"(?i)(?P<head>AUTHINFO\s+PASS\s+)(?P<val>\S+)"),
    re.compile(r"(?i)(?P<head>\b(?:Bearer|Basic|Token)\s+)(?P<val>[^\s,;&\"'<>\]}]+)"),
    re.compile(r"(?i)(?P<head>-hp)(?P<val>\S+)"),
    # XML/HTML element bodies: <password>x</password>, <meta type="password">x</meta>
    re.compile(
        rf"""(?isx)
        (?P<head><\s*(?:{_SECRET_KEYWORDS}|meta[^>]*\btype\s*=\s*["']?password\b[^>]*)\s*>)
        (?P<val>[^<]+)
        """
    ),
    # key = value / "key": "value" / key:value / key=value&next — covers conf,
    # JSON, form bodies and query strings, with optional quotes and whitespace.
    re.compile(
        rf"""(?ix)
        (?P<head>["']?\b{_SECRET_KEYWORDS}["']?\s*[:=]\s*
            ["']?(?:(?:Bearer|Basic|Token)\s+)?)
        (?P<val>[^\s,;&"'<>\]}}]+)
        """
    ),
]


def is_loopback_host(host: str) -> bool:
    """True only for literal loopback addresses (or ``localhost``).

    Loopback traffic never reaches a network, so plaintext there is not a
    transport downgrade. Names other than ``localhost`` are not resolved.
    """
    import ipaddress

    text = str(host or "").strip().strip("[]").lower()
    if not text:
        return False
    if text == "localhost" or text.endswith(".localhost"):
        return True
    try:
        return bool(ipaddress.ip_address(text).is_loopback)
    except ValueError:
        return False


def is_private_host(host: str) -> bool:
    """True only for hosts that are provably loopback or RFC1918/ULA/link-local.

    Names are never resolved: DNS answers are attacker-influenced, so anything
    that is not a literal private IP (or ``localhost``) counts as public and
    must keep full transport security.
    """
    import ipaddress

    text = str(host or "").strip().strip("[]").lower()
    if not text:
        return False
    if text == "localhost" or text.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False
    return bool(ip.is_loopback or ip.is_private or ip.is_link_local)


def host_from_url(url: str) -> str:
    """Hostname part of a URL (no port), empty when unparsable."""
    from urllib.parse import urlsplit

    try:
        return (urlsplit(str(url)).hostname or "").strip()
    except ValueError:
        return ""


def random_token(length: int, alphabet: str = RANDOM_ALPHABET) -> str:
    if length <= 0:
        raise ValueError("length must be positive")
    return "".join(secrets.choice(alphabet) for _ in range(length))


def random_archive_name(length: int = 50) -> str:
    return random_token(length)


def safe_archive_stem(source: Path, length: int) -> str:
    """Filesystem-safe archive/workspace name from an original file or folder name."""
    base = source.name if source.is_dir() else source.stem
    stem = re.sub(r"[^A-Za-z0-9._-]", "_", base).strip("._") or "archive"
    return stem[:length]


_ARCHIVE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,200}$")


def validate_archive_name(archive_name: str) -> str:
    """Reject path traversal / odd names before joining under tmp_dir."""
    if not archive_name or not _ARCHIVE_NAME_RE.fullmatch(archive_name):
        raise ValueError(f"invalid archive_name: {archive_name!r}")
    if archive_name in {".", ".."} or ".." in archive_name:
        raise ValueError(f"invalid archive_name: {archive_name!r}")
    return archive_name


def workspace_file_name(name: str) -> str:
    """Basename-only upload file name; reject separators and traversal."""
    if not name or name in {".", ".."} or "/" in name or "\\" in name:
        raise ValueError(f"invalid workspace file name: {name!r}")
    if Path(name).name != name:
        raise ValueError(f"invalid workspace file name: {name!r}")
    return name


def random_archive_password(length: int = 99) -> str:
    return random_token(length)


def random_from_header(
    length: int = 13, signature: str = MSG_ID_SIGNATURE
) -> str:
    return f"{random_token(length)}@{signature}.com"


def message_id_uuid() -> str:
    """Qt QUuid::Id128 — 32 hex digits, no dashes."""
    import uuid

    return uuid.uuid4().hex


def format_message_id(uuid_part: str, signature: str = MSG_ID_SIGNATURE) -> str:
    return f"{uuid_part}@{signature}"


def ensure_dir(path: Path, mode: int = 0o700, parents: bool = True, exist_ok: bool = True) -> Path:
    path.mkdir(parents=parents, exist_ok=exist_ok, mode=mode)
    try:
        os.chmod(path, mode)
    except OSError:
        pass
    return path


def ensure_runtime_dirs(settings: Settings) -> None:
    """Create monitor, NZB output, error, tmp, data, and log directories if missing."""
    for path in (
        settings.monitor_dir,
        settings.output_dir,
        settings.error_path,
        settings.tmp_dir,
        settings.data_dir,
        settings.log_dir,
    ):
        ensure_dir(path)


def free_disk_bytes(path: Path) -> int:
    path = path if path.exists() else path.parent
    usage = shutil.disk_usage(path)
    return int(usage.free)


# Headroom so status JSON, SQLite, and logs can still be written mid-upload.
# Prep uses min_free_bytes + source×multiplier; this is only for ENOSPC recovery.
RUNTIME_DISK_RESERVE_BYTES = 64 * 1024 * 1024


def wait_for_disk_space(
    paths: Iterable[Path],
    required: int,
    *,
    should_stop: Callable[[], bool] | None = None,
    poll_sec: float = 5.0,
    on_waiting: Callable[[int, int], None] | None = None,
) -> bool:
    """Block until every path's filesystem has at least ``required`` free bytes.

    Returns True when space is available, False if ``should_stop`` becomes true.
    """
    path_list = [p for p in paths]
    if not path_list:
        return True
    stop = should_stop or (lambda: False)
    while not stop():
        frees: list[int] = []
        for path in path_list:
            try:
                frees.append(free_disk_bytes(path))
            except OSError:
                frees.append(0)
        free = min(frees) if frees else 0
        if free >= required:
            return True
        if on_waiting is not None:
            try:
                on_waiting(free, required)
            except Exception:
                pass
        time.sleep(max(0.5, float(poll_sec)))
    return False


def required_prep_bytes(source_size: int, settings: Settings) -> int:
    """Bytes that must be free on the tmp filesystem before RAR/PAR2.

    Includes estimated prep footprint (``source_size * disk_space_multiplier``)
    plus ``min_free_bytes`` OS headroom so the system stays usable.
    """
    return int(source_size * settings.disk_space_multiplier) + settings.min_free_bytes


def has_enough_disk(path: Path, required: int) -> bool:
    """True if ``path``'s filesystem currently has at least ``required`` free bytes."""
    return free_disk_bytes(path) >= required


def is_under(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def find_symlinks(root: Path, *, limit: int = 20) -> list[Path]:
    """Symlinks inside a source tree (``root`` itself included)."""
    found: list[Path] = []
    if root.is_symlink():
        return [root]
    if not root.is_dir():
        return found
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            found.append(path)
            if len(found) >= limit:
                break
    return found


def assert_tree_without_symlinks(root: Path, *, what: str = "source") -> None:
    """Fail closed when a release tree contains symlinks.

    Both ``rar`` (without ``-ol``) and ``shutil.copytree`` follow links and
    store the *target's* content, so a link planted in a watched folder would
    publish any file the bot can read.
    """
    links = find_symlinks(root)
    if not links:
        return
    sample = ", ".join(str(p) for p in links[:5])
    raise OSError(
        f"refusing {what} containing symlink(s): {sample} — their targets "
        "would be packed and uploaded; replace them with real files or hardlinks"
    )


def safe_unlink(
    path: Path,
    *,
    expected_parent: Path | None = None,
    must_be_file: bool = True,
) -> None:
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink():
        raise OSError(f"refusing to delete symlink: {path}")
    if expected_parent is not None and not is_under(path, expected_parent):
        raise OSError(f"path escapes expected parent: {path} not under {expected_parent}")
    if must_be_file:
        if not path.is_file():
            raise OSError(f"expected a regular file: {path}")
        path.unlink()
        return
    if path.is_dir():
        raise OSError(f"refusing to unlink directory: {path}")
    path.unlink()


def safe_rmtree(path: Path, *, expected_parent: Path) -> None:
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink():
        raise OSError(f"refusing to delete symlink tree: {path}")
    parent = expected_parent.resolve()
    resolved = path.resolve()
    if resolved == parent:
        raise OSError("refusing to delete expected parent itself")
    try:
        resolved.relative_to(parent)
    except ValueError as exc:
        raise OSError(f"workspace escapes tmp parent: {path}") from exc
    shutil.rmtree(resolved)


def _atomic_write(path: Path, data: str | bytes, mode: int) -> None:
    """Write ``path`` via a temp file + ``os.replace``.

    On full-disk (ENOSPC) or other I/O errors the temp file is removed and the
    original ``OSError`` is re-raised once — never from nested close/cleanup.
    """
    ensure_dir(path.parent)
    text_mode = isinstance(data, str)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp: Path | None = Path(tmp_name)
    fh = None
    try:
        opener = "w" if text_mode else "wb"
        encoding = "utf-8" if text_mode else None
        fh = os.fdopen(fd, opener, encoding=encoding)
        fd = -1
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
        try:
            fh.close()
        except OSError:
            # Close can raise ENOSPC after a failed flush; fd is still released.
            pass
        fh = None
        assert tmp is not None
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
        ensure_dir(path.parent)
        os.replace(tmp, path)
        tmp = None
    except Exception:
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass
            fh = None
        raise
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def atomic_write_text(path: Path, text: str, mode: int = 0o600) -> None:
    _atomic_write(path, text, mode)


def atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    _atomic_write(path, data, mode)


def is_no_space_error(exc: BaseException) -> bool:
    """True for ENOSPC / Windows disk-full style errors."""
    if isinstance(exc, OSError):
        if exc.errno in {getattr(errno, "ENOSPC", 28), getattr(errno, "EDQUOT", 122)}:
            return True
        winerr = getattr(exc, "winerror", None)
        if winerr in {112, 39}:  # ERROR_DISK_FULL / ERROR_HANDLE_DISK_FULL
            return True
    cause = getattr(exc, "__cause__", None) or getattr(exc, "__context__", None)
    if cause is not None and cause is not exc:
        return is_no_space_error(cause)
    return False


def secret_encodings(secret: str) -> list[str]:
    """Every representation of ``secret`` that may appear in text output.

    A secret survives naive ``str.replace`` scrubbing as soon as something
    encodes it (URL query, JSON body, XML/HTML attribute), so each encoding is
    redacted too.
    """
    import html
    import json
    from urllib.parse import quote, quote_plus

    if not secret:
        return []
    forms = {
        secret,
        quote(secret, safe=""),
        quote_plus(secret),
        json.dumps(secret)[1:-1],
        html.escape(secret, quote=True),
        secret.encode("unicode_escape").decode("ascii", "replace"),
    }
    return [f for f in forms if f]


def scrub_secrets(text: str, extra_secrets: Iterable[str] | None = None) -> str:
    """Redact known secret values and ``key = value`` style secrets.

    Known values win over patterns: they are removed in every common encoding
    first, so a secret cannot slip through by being URL- or JSON-escaped.
    """
    cleaned = text
    forms: set[str] = set()
    for secret in extra_secrets or []:
        forms.update(secret_encodings(str(secret)))
    for form in sorted(forms, key=len, reverse=True):
        cleaned = cleaned.replace(form, REDACTED)
    for pat in _SECRET_PATTERNS:
        cleaned = pat.sub(_redact_match, cleaned)
    return cleaned


def _redact_match(match: re.Match[str]) -> str:
    """Replace the matched value, leaving an already-redacted one untouched."""
    value = match.group("val")
    if "REDACTED" in value:
        return match.group(0)
    return f"{match.group('head')}{REDACTED}"


def backoff_delay(
    attempt: int,
    *,
    initial: float = 5.0,
    maximum: float = 300.0,
    jitter: float = 2.0,
) -> float:
    delay = min(maximum, initial * (2 ** max(0, attempt)))
    if jitter > 0:
        delay += secrets.randbelow(int(jitter * 1000) + 1) / 1000.0
    return delay


def monotonic() -> float:
    return time.monotonic()


def utc_now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


def set_file_mode(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass
