"""Load operator settings from PyPostX.conf (ngPost-style key = value)."""

from __future__ import annotations

import re
from dataclasses import fields, replace
from pathlib import Path
from typing import Any

from pypostx.config import Settings, apply_security_lock
from pypostx.settings import NewznabTarget

# Keys that may appear in PyPostX.conf (operator-editable).
# Everything else either is locked security or internal (version, full_debug via CLI).
_CONF_KEYS: frozenset[str] = frozenset(
    {
        # Paths / runtime layout
        "monitor_dir",
        "output_dir",
        "work_dir",
        "error_dir_name",
        "tmp_dir_name",
        "data_dir_name",
        "log_dir_name",
        "history_filename",
        "db_filename",
        "lock_filename",
        "status_filename",
        "log_filename",
        # Groups / NNTP
        "groups",
        "nntp_host",
        "nntp_port",
        "nntp_ssl",
        "nntp_user",
        "nntp_pass",
        "nntp_allow_plaintext",
        "nntp_timeout_sec",
        "nntp_max_idle_sec",
        # Upload
        "connections",
        "threads",
        "retry",
        "upload_rounds",
        "upload_round_backoff_sec",
        "job_queue_max",
        "article_queue_max",
        "prepare_concurrency",
        # RAR / PAR2 / articles (sizes & binaries — not obfuscation)
        "rar_path",
        "rar_size",
        "par2_path",
        "par2_pct",
        "par2_memory_mb",
        "gen_par2",
        "article_size",
        # Monitor / cleanup
        "monitor_sec_delay_scan",
        "stability_checks",
        "stability_interval_sec",
        "rm_posted",
        "sfv_preflight_check",
        # Disk / reconnect / watchdog
        "min_free_bytes",
        "disk_space_multiplier",
        "reconnect_initial_sec",
        "reconnect_max_sec",
        "reconnect_jitter_sec",
        "watchdog_interval_sec",
        "no_progress_sec",
        "worker_heartbeat_sec",
        # Post-check
        "post_check",
        "post_check_rounds",
        "post_check_delay_sec",
        "post_check_stat_retries",
        # Logging / modes
        "log_level",
        "language",
        "log_max_bytes",
        "log_backup_count",
        # NNTmux / newznab-tmux nzbadd (blocks only; see [newznab] / [newznab.name])
        "newznab_enabled",
        "newznab_targets",
    }
)

# Rejected if present in PyPostX.conf — forced by apply_security_lock in config.py.
_SECURITY_KEYS = frozenset(
    {
        "obfuscate",
        "gen_name",
        "gen_pass",
        "gen_from",
        "compress",
        "msg_id_signature",
        "length_name",
        "length_pass",
        "from_local_length",
        "yenc_line_length",
        "yenc_name_min_length",
        "yenc_name_max_length",
        "rar_extra_options",
        "rar_no_root_folder",
        "history_mode",
        "db_mode",
    }
)

# ngPost-style aliases → Settings field names (top-level keys only).
# Server-block keys are handled separately in parse_conf_file.
_ALIASES: dict[str, str] = {
    "nzbpath": "output_dir",
    "nzb_path": "output_dir",
    "tmp_dir": "tmp_dir_name",
    "rar_path": "rar_path",
    "rar_size": "rar_size",
    "par2_pct": "par2_pct",
    "par2_path": "par2_path",
    "article_size": "article_size",
    "retry": "retry",
    "groups": "groups",
    "thread": "threads",
    "threads": "threads",
    "connection": "connections",
    "connections": "connections",
    "monitor_sec_delay_scan": "monitor_sec_delay_scan",
    "lang": "language",
    "language": "language",
    "newznab_enabled": "newznab_enabled",
}

_LINE_RE = re.compile(
    r"^\s*(?:(?P<section>\[(?P<section_name>[^\]]+)\])|"
    r"(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?P<value>.*?))\s*$"
)

_TYPE_SAMPLES: dict[str, Any] = {
    "monitor_dir": Path("."),
    "output_dir": Path("."),
    "work_dir": Path("."),
    "error_dir_name": "",
    "tmp_dir_name": "",
    "data_dir_name": "",
    "log_dir_name": "",
    "history_filename": "",
    "db_filename": "",
    "lock_filename": "",
    "status_filename": "",
    "log_filename": "",
    "newznab_enabled": False,
    "newznab_targets": (),
    "groups": ("alt.binaries.test",),
    "nntp_host": "",
    "nntp_port": 0,
    "nntp_ssl": True,
    "nntp_user": "",
    "nntp_pass": "",
    "nntp_allow_plaintext": False,
    "nntp_timeout_sec": 0.0,
    "nntp_max_idle_sec": 0.0,
    "connections": 0,
    "threads": 0,
    "retry": 0,
    "upload_rounds": 0,
    "upload_round_backoff_sec": 0.0,
    "job_queue_max": 0,
    "article_queue_max": 0,
    "prepare_concurrency": 0,
    "rar_path": Path("."),
    "rar_size": 0,
    "par2_path": Path("."),
    "par2_pct": 0,
    "par2_memory_mb": 0,
    "gen_par2": True,
    "article_size": 0,
    "monitor_sec_delay_scan": 0.0,
    "stability_checks": 0,
    "stability_interval_sec": 0.0,
    "rm_posted": True,
    "sfv_preflight_check": True,
    "min_free_bytes": 0,
    "disk_space_multiplier": 0.0,
    "reconnect_initial_sec": 0.0,
    "reconnect_max_sec": 0.0,
    "reconnect_jitter_sec": 0.0,
    "watchdog_interval_sec": 0.0,
    "no_progress_sec": 0.0,
    "worker_heartbeat_sec": 0.0,
    "post_check": True,
    "post_check_rounds": 0,
    "post_check_delay_sec": 0.0,
    "post_check_stat_retries": 0,
    "log_level": "INFO",
    "language": "english",
    "log_max_bytes": 0,
    "log_backup_count": 0,
}

def default_conf_paths(project_root: Path | None = None) -> list[Path]:
    """Search order for PyPostX.conf."""
    root = project_root or Path(__file__).resolve().parents[2]
    return [
        root / "PyPostX.conf",
        Path.cwd() / "PyPostX.conf",
        Path.home() / ".config" / "pypostx" / "PyPostX.conf",
    ]


def resolve_conf_path(
    explicit: Path | None = None,
    *,
    project_root: Path | None = None,
) -> Path:
    if explicit is not None:
        path = explicit.expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Config not found: {path}")
        return path
    for candidate in default_conf_paths(project_root):
        if candidate.is_file():
            return candidate.resolve()
    searched = ", ".join(str(p) for p in default_conf_paths(project_root))
    raise FileNotFoundError(
        "PyPostX.conf not found — the bot will not start without it. "
        "Copy or rename PyPostX.conf.example to PyPostX.conf and edit it. "
        f"Searched: {searched}"
    )


def _reject_duplicate(
    seen: set[tuple[str, str]],
    block: str,
    field: str,
    path: Path,
    lineno: int,
) -> None:
    """Reject a key that was already set in the same block.

    Last-one-wins hides a second ``nntp_ssl`` or ``apikey`` line further down
    the file, so ambiguity is an error.
    """
    marker = (block, field)
    if marker in seen:
        where = f"[{block}] " if block else ""
        raise ValueError(
            f"{path}:{lineno}: duplicate setting {field!r} in {where}config; "
            "remove the earlier or the later line"
        )
    seen.add(marker)


def _type_name(sample: Any) -> str:
    if isinstance(sample, bool):
        return "true/false"
    if isinstance(sample, int):
        return "integer"
    if isinstance(sample, float):
        return "number"
    if isinstance(sample, Path):
        return "path"
    if isinstance(sample, tuple):
        return "comma separated list"
    return "text"


def _bad_value(path: Path, lineno: int, key: str, sample: Any) -> ValueError:
    """Config error that names the key but never echoes the value.

    Parse errors are printed before logging (and its scrubbing) exists, so the
    rejected value — which may be ``nntp_pass`` or an api key — stays out.
    """
    return ValueError(
        f"{path}:{lineno}: bad value for {key} (expected {_type_name(sample)}); "
        "value not shown to avoid leaking secrets"
    )


def assert_conf_file_secure(path: Path) -> None:
    """Refuse a config that other local users can read or modify.

    ``PyPostX.conf`` holds the NNTP password and indexer api keys, and keys
    like ``rar_path`` select an executable — a group/world writable config is
    code execution, a readable one is credential disclosure.
    """
    import os
    import stat as stat_mod

    try:
        st = path.lstat()
    except OSError as exc:
        raise ValueError(f"cannot inspect config permissions: {path}: {exc}") from exc
    if stat_mod.S_ISLNK(st.st_mode):
        raise ValueError(
            f"{path} is a symlink; point --conf at the real file so its "
            "ownership and permissions can be verified"
        )
    if st.st_mode & 0o077:
        raise ValueError(
            f"{path} is accessible to other users (mode "
            f"{stat_mod.S_IMODE(st.st_mode):04o}). It holds nntp_pass and api "
            f"keys — run: chmod 600 {path}"
        )
    if hasattr(os, "geteuid") and st.st_uid not in {os.geteuid(), 0}:
        raise ValueError(
            f"{path} is owned by uid {st.st_uid}, not by the user running "
            "PyPostX; refusing to read credentials from a foreign-owned file"
        )


def _parse_bool(raw: str) -> bool:
    v = raw.strip().lower()
    if v in {"1", "true", "yes", "on"}:
        return True
    if v in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"invalid boolean: {raw!r}")


def _parse_int(field_name: str, text: str) -> int:
    return int(text, 10)


def _coerce(field_name: str, raw: str, sample: Any) -> Any:
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
        text = text[1:-1]
    if field_name == "groups":
        parts = [p.strip() for p in text.split(",") if p.strip()]
        if not parts:
            raise ValueError("groups must list at least one newsgroup")
        return tuple(parts)
    if field_name == "log_level":
        return text.upper()
    if field_name == "language":
        from pypostx.language import normalize_language

        return normalize_language(text)
    if isinstance(sample, bool):
        return _parse_bool(text)
    if isinstance(sample, int) and not isinstance(sample, bool):
        return _parse_int(field_name, text)
    if isinstance(sample, float):
        return float(text)
    if isinstance(sample, Path):
        return Path(text).expanduser()
    return text


# Keys allowed inside a [server] block (ngPost-compatible names).
_SERVER_FIELD_ALIASES: dict[str, str] = {
    "host": "nntp_host",
    "port": "nntp_port",
    "ssl": "nntp_ssl",
    "user": "nntp_user",
    "pass": "nntp_pass",
    "connection": "connections",
    "connections": "connections",
    "nzbcheck": "post_check",
    "nzb_check": "post_check",
    "allow_plaintext": "nntp_allow_plaintext",
    "nntp_allow_plaintext": "nntp_allow_plaintext",
}

# Keys allowed inside a [newznab] / [newznab.name] block.
# Mapped to NewznabTarget field names (not Settings.*).
_NEWZNAB_FIELD_ALIASES: dict[str, str] = {
    "url": "url",
    "host": "url",
    "apikey": "apikey",
    "api_key": "apikey",
    "api_token": "apikey",
    "pass": "apikey",
    "cat": "cat",
    "category": "cat",
    "path": "path",
    "upload_nfo": "upload_nfo",
    "ssl_verify": "ssl_verify",
    "timeout_sec": "timeout_sec",
    "timeout": "timeout_sec",
    "allow_plaintext": "allow_plaintext",
    "upload_password_meta": "upload_password_meta",
}

_NEWZNAB_TARGET_SAMPLES: dict[str, Any] = {
    "enabled": True,
    "url": "",
    "apikey": "",
    "cat": "",
    "path": "",
    "upload_nfo": True,
    "ssl_verify": True,
    "timeout_sec": 0.0,
    "allow_plaintext": False,
    "upload_password_meta": False,
}

_NEWZNAB_SECTION_ROOTS = frozenset({"newznab", "nntmux", "indexer"})


def _strip_inline_comment(value_raw: str) -> str:
    """Drop a trailing ``# comment`` without mangling values that contain ``#``.

    A ``#`` only starts a comment when it follows whitespace (or opens the
    value). Otherwise passwords and api keys such as ``abc#def`` were silently
    truncated, which turned into a confusing authentication failure.
    """
    if "#" not in value_raw:
        return value_raw
    quote: str | None = None
    for idx, ch in enumerate(value_raw):
        if quote is not None:
            if ch == quote:
                quote = None
            continue
        if ch in {"'", '"'}:
            quote = ch
            continue
        if ch == "#" and (idx == 0 or value_raw[idx - 1].isspace()):
            return value_raw[:idx].rstrip()
    return value_raw.rstrip()


def _apply_enabled_server(overrides: dict[str, Any], servers: list[dict[str, Any]], path: Path) -> None:
    """Require exactly one enabled [server] and merge it into overrides."""
    if not servers:
        return
    enabled = [s for s in servers if s.get("enabled") is True]
    if not enabled:
        raise ValueError(
            f"{path}: no [server] has enabled = true "
            f"({len(servers)} server block(s) found)"
        )
    if len(enabled) > 1:
        hosts = [str(s.get("nntp_host", "?")) for s in enabled]
        raise ValueError(
            f"{path}: exactly one [server] may have enabled = true "
            f"(enabled: {', '.join(hosts)})"
        )
    chosen = enabled[0]
    for key, value in chosen.items():
        if key == "enabled":
            continue
        overrides[key] = value


def _normalize_newznab_url(value: str) -> str:
    """Trim the trailing slash. A missing scheme is rejected, never guessed."""
    from pypostx.newznab import normalize_indexer_url

    return normalize_indexer_url(value)


def _parse_newznab_section_name(name: str) -> str | None:
    """Return target name for a newznab section, or None if not a newznab section.

    ``newznab`` / ``nntmux`` / ``indexer`` → ``""`` (global / default block).
    ``newznab.pi`` / ``nntmux.backup`` → ``"pi"`` / ``"backup"``.
    """
    root = name
    suffix = ""
    for sep in (".", ":"):
        if sep in name:
            root, _, suffix = name.partition(sep)
            root = root.strip()
            suffix = suffix.strip()
            break
    if root not in _NEWZNAB_SECTION_ROOTS:
        return None
    if not suffix:
        return ""
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", suffix):
        raise ValueError(
            f"invalid newznab target name {suffix!r} "
            "(use letters, digits, _ or -; start with alphanumeric)"
        )
    return suffix


def _newznab_target_from_raw(name: str, raw: dict[str, Any], defaults: dict[str, Any]) -> NewznabTarget:
    merged = {**defaults, **raw}
    url = merged.get("url", "")
    if isinstance(url, str):
        try:
            url = _normalize_newznab_url(url)
        except ValueError as exc:
            label = f"[newznab.{name}]" if name != "default" else "[newznab]"
            raise ValueError(f"{label}: {exc}") from exc
    return NewznabTarget(
        name=name,
        enabled=bool(merged.get("enabled", True)),
        url=str(url or ""),
        apikey=str(merged.get("apikey", "") or ""),
        cat=str(merged.get("cat", "5000") or "5000"),
        path=str(merged.get("path", "/api/v2/nzbadd") or "/api/v2/nzbadd"),
        upload_nfo=bool(merged.get("upload_nfo", True)),
        ssl_verify=bool(merged.get("ssl_verify", True)),
        timeout_sec=float(merged.get("timeout_sec", 60.0) or 60.0),
        allow_plaintext=bool(merged.get("allow_plaintext", False)),
        upload_password_meta=bool(merged.get("upload_password_meta", False)),
    )


def _apply_newznab_blocks(
    overrides: dict[str, Any],
    *,
    global_block: dict[str, Any] | None,
    named_blocks: dict[str, dict[str, Any]],
    path: Path,
) -> None:
    """Build ``newznab_enabled`` + ``newznab_targets`` from conf blocks.

    No ``[newznab]`` / ``[newznab.name]`` at all → master off, empty targets.
    """
    global_raw = dict(global_block or {})
    has_global = global_block is not None
    if has_global:
        master_enabled = bool(global_raw.pop("enabled", False))
    elif named_blocks:
        # Named-only: refined below to any(target.enabled).
        master_enabled = True
    else:
        overrides["newznab_enabled"] = False
        overrides["newznab_targets"] = ()
        return

    # Defaults for named targets (and for a legacy single-block target).
    defaults = {
        "upload_nfo": global_raw.get("upload_nfo", True),
        "ssl_verify": global_raw.get("ssl_verify", True),
        "timeout_sec": global_raw.get("timeout_sec", 60.0),
        "cat": global_raw.get("cat", "5000"),
        "path": global_raw.get("path", "/api/v2/nzbadd"),
        "allow_plaintext": global_raw.get("allow_plaintext", False),
        "upload_password_meta": global_raw.get("upload_password_meta", False),
    }

    targets: list[NewznabTarget] = []
    seen_urls: set[str] = set()

    if named_blocks:
        # When named blocks exist, bare [newznab] url/apikey are defaults-only
        # (master switch); endpoints live in [newznab.name].
        for name in sorted(named_blocks):
            target = _newznab_target_from_raw(name, named_blocks[name], defaults)
            key = target.url.strip().lower()
            if key and key in seen_urls:
                raise ValueError(f"{path}: duplicate newznab url {target.url!r}")
            if key:
                seen_urls.add(key)
            targets.append(target)
    elif has_global:
        # Backward compatible single [newznab] with url/apikey.
        has_endpoint = bool(str(global_raw.get("url", "")).strip()) or bool(
            str(global_raw.get("apikey", "")).strip()
        )
        if has_endpoint:
            target = _newznab_target_from_raw(
                "default",
                {**global_raw, "enabled": master_enabled},
                defaults,
            )
            # Single-block: the target follows the master switch.
            targets.append(replace(target, enabled=master_enabled))

    if not has_global and named_blocks:
        master_enabled = any(t.enabled for t in targets)

    overrides["newznab_enabled"] = master_enabled
    overrides["newznab_targets"] = tuple(targets)

    if master_enabled:
        active = [t for t in targets if t.enabled]
        if not active:
            raise ValueError(
                f"{path}: [newznab] enabled = true requires at least one enabled "
                "target with url= and apikey= ([newznab] or [newznab.name])"
            )
        for target in active:
            label = f"[newznab.{target.name}]" if target.name != "default" else "[newznab]"
            if not target.url.strip():
                raise ValueError(f"{path}: {label} enabled requires url= (or host=)")
            if not target.apikey.strip():
                raise ValueError(f"{path}: {label} enabled requires apikey=")


def parse_conf_file(path: Path) -> dict[str, Any]:
    """Parse ngPost-like conf into Settings field overrides.

    Multiple ``[server]`` blocks are allowed. Exactly one must have
    ``enabled = true``; that block supplies host/port/ssl/user/pass/connection
    (and optional ``nzbCheck`` → ``post_check``). A later operator key
    (``threads``, ``rar_size``, ``post_check_rounds``, …) ends the block
    and is applied globally.

    Optional ``[newznab]`` is the master switch (+ defaults). Repeat
    ``[newznab.name]`` for multiple indexers, or put ``url``/``apikey`` in
    ``[newznab]`` alone for a single target.
    """
    text = path.read_text(encoding="utf-8")
    overrides: dict[str, Any] = {}
    servers: list[dict[str, Any]] = []
    current_server: dict[str, Any] | None = None
    current_newznab: dict[str, Any] | None = None
    current_newznab_name: str | None = None
    newznab_global: dict[str, Any] | None = None
    newznab_named: dict[str, dict[str, Any]] = {}
    section: str | None = None
    known_fields = {f.name for f in fields(Settings)}
    # (block, resolved field) pairs already seen — ambiguous config is rejected
    # instead of silently letting the last line win. Each [server] block gets
    # its own scope, since several servers may be defined.
    seen_keys: set[tuple[str, str]] = set()
    server_index = 0

    def _close_server() -> None:
        nonlocal current_server
        if current_server is not None:
            # Default enabled=True when the key is omitted (single-server confs).
            current_server.setdefault("enabled", True)
            servers.append(current_server)
            current_server = None

    def _close_newznab() -> None:
        nonlocal current_newznab, current_newznab_name, newznab_global
        if current_newznab is None:
            return
        name = current_newznab_name if current_newznab_name is not None else ""
        if name == "":
            if newznab_global is not None:
                raise ValueError(f"{path}: only one bare [newznab] block is allowed")
            current_newznab.setdefault("enabled", False)
            newznab_global = current_newznab
        else:
            if name in newznab_named:
                raise ValueError(f"{path}: duplicate [newznab.{name}] block")
            current_newznab.setdefault("enabled", True)
            newznab_named[name] = current_newznab
        current_newznab = None
        current_newznab_name = None

    def _close_sections() -> None:
        _close_server()
        _close_newznab()

    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith(";"):
            continue
        m = _LINE_RE.match(line)
        if not m:
            raise ValueError(f"{path}:{lineno}: cannot parse line: {line!r}")
        if m.group("section"):
            name = m.group("section_name").strip().lower()
            if name == "server":
                _close_sections()
                current_server = {}
                server_index += 1
                section = "server"
            else:
                try:
                    nn_name = _parse_newznab_section_name(name)
                except ValueError as exc:
                    raise ValueError(f"{path}:{lineno}: {exc}") from exc
                if nn_name is not None:
                    _close_sections()
                    current_newznab = {}
                    current_newznab_name = nn_name
                    section = "newznab"
                else:
                    _close_sections()
                    section = name
            continue

        key_raw = m.group("key")
        value_raw = _strip_inline_comment(m.group("value") or "")
        key = key_raw.strip().lower()

        if section == "server":
            if current_server is None:
                raise ValueError(f"{path}:{lineno}: key outside [server] block")
            if key in _SECURITY_KEYS:
                raise ValueError(
                    f"{path}:{lineno}: {key!r} is a security setting locked in "
                    "src/pypostx/config.py and cannot be set in PyPostX.conf"
                )
            server_block = f"server:{server_index}"
            if key == "enabled":
                _reject_duplicate(seen_keys, server_block, "enabled", path, lineno)
                try:
                    current_server["enabled"] = _parse_bool(value_raw)
                except Exception as exc:
                    raise _bad_value(path, lineno, "enabled", True) from exc
                continue
            field = _SERVER_FIELD_ALIASES.get(key)
            if field is not None:
                _reject_duplicate(seen_keys, server_block, field, path, lineno)
                try:
                    current_server[field] = _coerce(field, value_raw, _TYPE_SAMPLES[field])
                except Exception as exc:
                    raise _bad_value(path, lineno, key, _TYPE_SAMPLES[field]) from exc
                continue
            # Operator keys after the block are global (example: threads, rar_size).
            top = _ALIASES.get(key, key)
            if top in _CONF_KEYS and top in known_fields:
                _close_server()
                section = None
            else:
                continue

        if section == "newznab":
            if current_newznab is None:
                raise ValueError(f"{path}:{lineno}: key outside [newznab] block")
            if key in _SECURITY_KEYS:
                raise ValueError(
                    f"{path}:{lineno}: {key!r} is a security setting locked in "
                    "src/pypostx/config.py and cannot be set in PyPostX.conf"
                )
            block = f"newznab:{current_newznab_name or ''}"
            if key == "enabled":
                _reject_duplicate(seen_keys, block, "enabled", path, lineno)
                try:
                    current_newznab["enabled"] = _parse_bool(value_raw)
                except Exception as exc:
                    raise _bad_value(path, lineno, "enabled", True) from exc
                continue
            field = _NEWZNAB_FIELD_ALIASES.get(key)
            if field is not None:
                sample = _NEWZNAB_TARGET_SAMPLES[field]
                _reject_duplicate(seen_keys, block, field, path, lineno)
                try:
                    current_newznab[field] = _coerce(field, value_raw, sample)
                except Exception as exc:
                    raise _bad_value(path, lineno, key, sample) from exc
                continue
            top = _ALIASES.get(key, key)
            if top in _CONF_KEYS and top in known_fields:
                _close_newznab()
                section = None
            else:
                continue

        key = _ALIASES.get(key, key)
        if key in _SECURITY_KEYS:
            raise ValueError(
                f"{path}:{lineno}: {key!r} is a security setting locked in "
                "src/pypostx/config.py and cannot be set in PyPostX.conf"
            )
        if key not in _CONF_KEYS or key not in known_fields:
            continue

        _reject_duplicate(seen_keys, "", key, path, lineno)
        try:
            overrides[key] = _coerce(key, value_raw, _TYPE_SAMPLES[key])
        except Exception as exc:
            raise _bad_value(path, lineno, key, _TYPE_SAMPLES[key]) from exc

    _close_sections()
    _apply_enabled_server(overrides, servers, path)
    _apply_newznab_blocks(
        overrides,
        global_block=newznab_global,
        named_blocks=newznab_named,
        path=path,
    )
    return overrides


def load_settings(
    conf_path: Path | None = None,
    *,
    project_root: Path | None = None,
    require_conf: bool = True,
) -> Settings:
    """Load Settings from PyPostX.conf and force security locks."""
    if require_conf:
        path = resolve_conf_path(conf_path, project_root=project_root)
        assert_conf_file_secure(path)
        overrides = parse_conf_file(path)
    elif conf_path is not None and conf_path.expanduser().is_file():
        path = conf_path.expanduser().resolve()
        assert_conf_file_secure(path)
        overrides = parse_conf_file(path)
    else:
        overrides = {}

    for locked in _SECURITY_KEYS:
        overrides.pop(locked, None)

    settings = replace(Settings(), **overrides)
    return apply_security_lock(settings)
