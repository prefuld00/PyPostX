"""Language packs for setting help texts.

Variable names live here. Translated strings live in ``lang/<name>.conf``
(e.g. ``lang/english.conf``, ``lang/german.conf``).

Select a pack in ``PyPostX.conf``::

    language = english
    # language = german

Runtime logs stay English; these packs document operator/security keys.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

# Project root: src/pypostx/language.py → parents[2]
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_LANG_DIR = _PROJECT_ROOT / "lang"
_DEFAULT_LANGUAGE = "english"

_LINE_RE = re.compile(
    r"^\s*(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?P<value>.*?)\s*$"
)

# Aliases → canonical pack stem (filename without .conf)
_LANGUAGE_ALIASES: dict[str, str] = {
    "en": "english",
    "english": "english",
    "de": "german",
    "german": "german",
    "deutsch": "german",
}

# Operator settings → PyPostX.conf
OPERATOR_KEYS: tuple[str, ...] = (
    "monitor_dir",
    "output_dir",
    "work_dir",
    "error_dir_name",
    "tmp_dir_name",
    "sfv_preflight_check",
    "data_dir_name",
    "log_dir_name",
    "history_filename",
    "db_filename",
    "lock_filename",
    "status_filename",
    "log_filename",
    "monitor_sec_delay_scan",
    "stability_checks",
    "stability_interval_sec",
    "rm_posted",
    "gen_par2",
    "rar_path",
    "rar_size",
    "par2_path",
    "par2_pct",
    "par2_memory_mb",
    "article_size",
    "groups",
    "nntp_host",
    "nntp_port",
    "nntp_ssl",
    "nntp_user",
    "nntp_pass",
    "nntp_allow_plaintext",
    "nntp_timeout_sec",
    "nntp_max_idle_sec",
    "connections",
    "threads",
    "retry",
    "upload_rounds",
    "upload_round_backoff_sec",
    "post_check",
    "post_check_rounds",
    "post_check_delay_sec",
    "post_check_stat_retries",
    "job_queue_max",
    "article_queue_max",
    "prepare_concurrency",
    "min_free_bytes",
    "disk_space_multiplier",
    "reconnect_initial_sec",
    "reconnect_max_sec",
    "reconnect_jitter_sec",
    "watchdog_interval_sec",
    "no_progress_sec",
    "worker_heartbeat_sec",
    "log_max_bytes",
    "log_backup_count",
    "log_level",
    "language",
    "newznab_enabled",
    "newznab_targets",
)

# Security settings → src/pypostx/config.py (not overridable via PyPostX.conf)
SECURITY_KEYS: tuple[str, ...] = (
    "compress",
    "gen_name",
    "gen_pass",
    "gen_from",
    "obfuscate",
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
)

ALL_KEYS: tuple[str, ...] = OPERATOR_KEYS + SECURITY_KEYS
OPERATOR_KEY_SET = frozenset(OPERATOR_KEYS)
SECURITY_KEY_SET = frozenset(SECURITY_KEYS)
ALL_KEY_SET = frozenset(ALL_KEYS)


def lang_dir(project_root: Path | None = None) -> Path:
    """Directory that holds ``*.conf`` language packs."""
    if project_root is not None:
        return Path(project_root) / "lang"
    return _DEFAULT_LANG_DIR


def normalize_language(name: str) -> str:
    """Map aliases (``de``, ``en``, …) to a pack stem."""
    key = str(name or "").strip().lower()
    if not key:
        return _DEFAULT_LANGUAGE
    return _LANGUAGE_ALIASES.get(key, key)


def available_languages(project_root: Path | None = None) -> list[str]:
    """Sorted pack stems found under ``lang/`` (``english``, ``german``, …)."""
    directory = lang_dir(project_root)
    if not directory.is_dir():
        return []
    return sorted(p.stem.lower() for p in directory.glob("*.conf") if p.is_file())


def resolve_language_file(
    language: str = _DEFAULT_LANGUAGE,
    *,
    project_root: Path | None = None,
) -> Path:
    """Return the ``.conf`` path for ``language`` (falls back to english)."""
    directory = lang_dir(project_root)
    stem = normalize_language(language)
    path = directory / f"{stem}.conf"
    if path.is_file():
        return path
    fallback = directory / f"{_DEFAULT_LANGUAGE}.conf"
    if fallback.is_file():
        return fallback
    raise FileNotFoundError(
        f"Language pack not found for {language!r} (looked for {path} "
        f"and fallback {fallback})"
    )


def _parse_lang_conf(path: Path) -> dict[str, str]:
    texts: dict[str, str] = {}
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith(";"):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            continue
        m = _LINE_RE.match(line)
        if not m:
            raise ValueError(f"{path}:{lineno}: cannot parse line: {line!r}")
        key = m.group("key").strip()
        value = (m.group("value") or "").strip()
        if "#" in value:
            # strip unquoted trailing comments
            in_q = False
            out: list[str] = []
            for ch in value:
                if ch in {"'", '"'}:
                    in_q = not in_q
                if ch == "#" and not in_q:
                    break
                out.append(ch)
            value = "".join(out).rstrip()
        texts[key] = value
    return texts


@lru_cache(maxsize=8)
def load_setting_help(
    language: str = _DEFAULT_LANGUAGE,
    *,
    project_root: str | None = None,
) -> dict[str, str]:
    """Load help texts for all known keys from ``lang/<language>.conf``.

    Missing keys fall back to the English pack (then to the bare key name).
    """
    root = Path(project_root) if project_root else None
    path = resolve_language_file(language, project_root=root)
    loaded = _parse_lang_conf(path)
    english: dict[str, str] = {}
    if normalize_language(language) != _DEFAULT_LANGUAGE:
        try:
            english = _parse_lang_conf(
                resolve_language_file(_DEFAULT_LANGUAGE, project_root=root)
            )
        except FileNotFoundError:
            english = {}

    out: dict[str, str] = {}
    for key in ALL_KEYS:
        text = loaded.get(key) or english.get(key) or key
        out[key] = text
    return out


def operator_help(
    language: str = _DEFAULT_LANGUAGE,
    *,
    project_root: Path | None = None,
) -> dict[str, str]:
    help_all = load_setting_help(
        language,
        project_root=str(project_root) if project_root else None,
    )
    return {k: help_all[k] for k in OPERATOR_KEYS}


def security_help(
    language: str = _DEFAULT_LANGUAGE,
    *,
    project_root: Path | None = None,
) -> dict[str, str]:
    help_all = load_setting_help(
        language,
        project_root=str(project_root) if project_root else None,
    )
    return {k: help_all[k] for k in SECURITY_KEYS}


def setting_help(
    language: str = _DEFAULT_LANGUAGE,
    *,
    project_root: Path | None = None,
) -> dict[str, str]:
    """Full help map (operator + security) for ``language``."""
    return load_setting_help(
        language,
        project_root=str(project_root) if project_root else None,
    )


# Backward-compatible names (English pack, loaded lazily on first access).
def __getattr__(name: str) -> dict[str, str]:
    if name == "OPERATOR_HELP":
        return operator_help(_DEFAULT_LANGUAGE)
    if name == "SECURITY_HELP":
        return security_help(_DEFAULT_LANGUAGE)
    if name == "SETTING_HELP":
        return setting_help(_DEFAULT_LANGUAGE)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
