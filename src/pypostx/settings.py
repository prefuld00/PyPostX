"""Settings dataclass (internal data model).

Do **not** edit operator values here — use ``PyPostX.conf``.
Do **not** edit security/obfuscation here — use ``config.py``.

Defaults exist only so unit tests can construct ``Settings(...)`` without a conf file.
Production always loads via ``conf_loader.load_settings``.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path

from pypostx import __version__

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class NewznabTarget:
    """One NNTmux / newznab-tmux indexer for post-Usenet ``nzbadd``.

    Transport-security fields default to the strict setting: plaintext HTTP
    and the archive password inside the NZB both need an explicit opt-in per
    target, so adding an indexer cannot silently weaken an existing one.
    """

    name: str
    enabled: bool = True
    url: str = ""
    apikey: str = ""
    cat: str = "5000"
    path: str = "/api/v2/nzbadd"
    upload_nfo: bool = True
    ssl_verify: bool = True
    timeout_sec: float = 60.0
    allow_plaintext: bool = False
    upload_password_meta: bool = False


def _newznab_target_problems(target: NewznabTarget) -> list[str]:
    """Validation for one enabled indexer target (fail closed on weak transport)."""
    from pypostx.utils import host_from_url, is_loopback_host, is_private_host

    label = f"[newznab.{target.name}]" if target.name != "default" else "[newznab]"
    problems: list[str] = []
    url = str(target.url).strip()
    lower = url.lower()
    if not url:
        problems.append(f"{label} url must be set when enabled")
    elif not (lower.startswith("http://") or lower.startswith("https://")):
        problems.append(
            f"{label} url must start with http:// or https:// "
            "(no scheme is never assumed)"
        )
    host = host_from_url(url)
    if (
        lower.startswith("http://")
        and not target.allow_plaintext
        and not is_loopback_host(host)
    ):
        problems.append(
            f"{label} url uses plaintext http:// — the api key and NZB would "
            "travel unencrypted; use https:// or set allow_plaintext = true"
        )
    if not target.ssl_verify:
        if not lower.startswith("https://"):
            problems.append(f"{label} ssl_verify = false is only meaningful for https:// urls")
        elif not is_private_host(host):
            problems.append(
                f"{label} ssl_verify = false is refused for public host {host!r} "
                "(allowed only for loopback / private addresses)"
            )
    if not str(target.apikey).strip():
        problems.append(f"{label} apikey must be set when enabled")
    if target.timeout_sec <= 0:
        problems.append(f"{label} timeout_sec must be > 0")
    path = str(target.path).strip()
    if not path.startswith("/"):
        problems.append(f"{label} path must start with / (e.g. /api/v2/nzbadd)")
    return problems


@dataclass(frozen=True)
class Settings:
    """Immutable runtime settings."""

    version: str = __version__

    # --- filled from PyPostX.conf in production ---
    monitor_dir: Path = Path("/path/usenet_upload")
    output_dir: Path = Path("/path/nzb_output")
    work_dir: Path = field(default_factory=lambda: _PROJECT_ROOT)
    error_dir_name: str = "usenet_error"
    tmp_dir_name: str = "usenet_tmp"
    sfv_preflight_check: bool = True
    data_dir_name: str = "data"
    log_dir_name: str = "logs"
    history_filename: str = "pypostx_history.csv"
    db_filename: str = "pypostx.sqlite3"
    lock_filename: str = "pypostx.lock"
    status_filename: str = "pypostx.status.json"
    log_filename: str = "pypostx.log"
    monitor_sec_delay_scan: float = 1.0
    stability_checks: int = 3
    stability_interval_sec: float = 1.0
    rm_posted: bool = True
    gen_par2: bool = True
    rar_path: Path = Path("/usr/bin/rar")
    rar_size: int = 500
    par2_path: Path = Path("/usr/bin/par2")
    par2_pct: int = 100
    par2_memory_mb: int = 8192
    article_size: int = 716800
    groups: tuple[str, ...] = ("alt.binaries.test", "alt.binaries.misc")
    nntp_host: str = "news.example.com"
    nntp_port: int = 563
    nntp_ssl: bool = True
    nntp_user: str = ""
    nntp_pass: str = ""
    # Plaintext NNTP sends AUTHINFO PASS in the clear — opt-in, never implicit.
    nntp_allow_plaintext: bool = False
    nntp_timeout_sec: float = 30.0
    nntp_max_idle_sec: float = 90.0
    connections: int = 40
    threads: int = 8
    retry: int = 5
    upload_rounds: int = 20
    upload_round_backoff_sec: float = 15.0
    post_check: bool = True
    post_check_rounds: int = 3
    post_check_delay_sec: float = 0.0
    post_check_stat_retries: int = 3
    job_queue_max: int = 32
    article_queue_max: int = 64
    prepare_concurrency: int = 1
    min_free_bytes: int = 2147483648
    disk_space_multiplier: float = 2.5
    reconnect_initial_sec: float = 5.0
    reconnect_max_sec: float = 300.0
    reconnect_jitter_sec: float = 2.0
    watchdog_interval_sec: float = 10.0
    no_progress_sec: float = 600.0
    worker_heartbeat_sec: float = 120.0
    log_max_bytes: int = 10485760
    log_backup_count: int = 10
    log_level: str = "INFO"
    language: str = "english"
    full_debug: bool = False

    # --- NNTmux / newznab-tmux nzbadd ---
    # Do not edit here. Set [newznab] / [newznab.name] in PyPostX.conf.
    newznab_enabled: bool = False
    newznab_targets: tuple[NewznabTarget, ...] = ()

    # --- filled from config.py via apply_security_lock ---
    history_mode: int = 0o600  # locked HISTORY_MODE
    db_mode: int = 0o600  # locked DB_MODE
    compress: bool = True
    gen_name: bool = True
    gen_pass: bool = True
    gen_from: bool = True
    obfuscate: bool = True
    msg_id_signature: str = "PyPostX"
    length_name: int = 50
    length_pass: int = 99
    from_local_length: int = 13
    yenc_line_length: int = 128
    yenc_name_min_length: int = 32
    yenc_name_max_length: int = 62
    rar_extra_options: tuple[str, ...] = ("-ep1", "-m0")
    rar_no_root_folder: bool = True

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        problems: list[str] = []
        if self.article_size < 1:
            problems.append("article_size must be >= 1")
        if self.rar_size < 0:
            problems.append("rar_size must be >= 0 (0 = no RAR volume split)")
        if self.par2_pct < 0:
            problems.append("par2_pct must be >= 0 (0 = skip PAR2)")
        if self.connections < 1:
            problems.append("connections must be >= 1")
        if self.threads < 1:
            problems.append("threads must be >= 1")
        if self.retry < 1:
            problems.append("retry must be >= 1")
        if self.upload_rounds < 1:
            problems.append("upload_rounds must be >= 1")
        if self.post_check_rounds < 1:
            problems.append("post_check_rounds must be >= 1")
        if self.post_check_delay_sec < 0:
            problems.append("post_check_delay_sec must be >= 0")
        if self.post_check_stat_retries < 1:
            problems.append("post_check_stat_retries must be >= 1")
        if self.prepare_concurrency < 1:
            problems.append("prepare_concurrency must be >= 1")
        if self.stability_checks < 1:
            problems.append("stability_checks must be >= 1")
        if self.monitor_sec_delay_scan <= 0:
            problems.append("monitor_sec_delay_scan must be > 0")
        if self.stability_interval_sec <= 0:
            problems.append("stability_interval_sec must be > 0")
        if self.watchdog_interval_sec <= 0:
            problems.append("watchdog_interval_sec must be > 0")
        if self.no_progress_sec <= 0:
            problems.append("no_progress_sec must be > 0")
        if self.worker_heartbeat_sec <= 0:
            problems.append("worker_heartbeat_sec must be > 0")
        if self.nntp_timeout_sec <= 0:
            problems.append("nntp_timeout_sec must be > 0")
        if self.nntp_max_idle_sec <= 0:
            problems.append("nntp_max_idle_sec must be > 0")
        if self.upload_round_backoff_sec < 0:
            problems.append("upload_round_backoff_sec must be >= 0")
        if self.reconnect_initial_sec <= 0:
            problems.append("reconnect_initial_sec must be > 0")
        if self.reconnect_max_sec < self.reconnect_initial_sec:
            problems.append("reconnect_max_sec must be >= reconnect_initial_sec")
        if self.min_free_bytes < 0:
            problems.append("min_free_bytes must be >= 0")
        if self.disk_space_multiplier <= 0:
            problems.append("disk_space_multiplier must be > 0")
        if self.length_name < 1:
            problems.append("length_name must be >= 1")
        if self.gen_pass and self.length_pass < 1:
            problems.append("length_pass must be >= 1 when gen_pass is True")
        if self.from_local_length < 1:
            problems.append("from_local_length must be >= 1")
        if self.yenc_line_length < 1:
            problems.append("yenc_line_length must be >= 1")
        if self.yenc_name_min_length < 1:
            problems.append("yenc_name_min_length must be >= 1")
        if self.yenc_name_max_length < self.yenc_name_min_length:
            problems.append("yenc_name_max_length must be >= yenc_name_min_length")
        if self.par2_memory_mb < 1:
            problems.append("par2_memory_mb must be >= 1")
        if self.nntp_port < 1 or self.nntp_port > 65535:
            problems.append("nntp_port must be 1..65535")
        if not str(self.nntp_host).strip():
            problems.append("nntp_host must not be empty")
        if not self.groups:
            problems.append("groups must contain at least one newsgroup")
        for group in self.groups:
            # A CR/LF here would end up in the Newsgroups header and could
            # append further headers to every posted article.
            if any(ch in group for ch in ("\r", "\n", "\x00", ",")) or not group.strip():
                problems.append(f"invalid newsgroup name: {group!r}")
        if self.log_backup_count < 0:
            problems.append("log_backup_count must be >= 0")
        if str(self.log_level).upper() not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            problems.append("log_level must be DEBUG, INFO, WARNING, or ERROR")
        lang = str(self.language).strip().lower()
        if not lang or "/" in lang or "\\" in lang or ".." in lang:
            problems.append("language must be a single pack name (e.g. english, german)")
        else:
            from pypostx.language import available_languages, normalize_language

            stem = normalize_language(lang)
            packs = available_languages()
            if packs and stem not in packs:
                problems.append(
                    f"language must be one of: {', '.join(packs)} (got {self.language!r})"
                )
        if not self.nntp_ssl and not self.nntp_allow_plaintext:
            problems.append(
                "nntp_ssl = false sends AUTHINFO PASS in cleartext; set "
                "nntp_allow_plaintext = true in PyPostX.conf to accept that risk"
            )
        if self.newznab_enabled:
            active = [t for t in self.newznab_targets if t.enabled]
            if not active:
                problems.append(
                    "newznab_targets must list at least one enabled indexer when "
                    "[newznab] enabled = true"
                )
            for target in active:
                problems.extend(_newznab_target_problems(target))
        if not str(self.tmp_dir_name).strip() or "/" in self.tmp_dir_name or "\\" in self.tmp_dir_name:
            problems.append("tmp_dir_name must be a single directory name")
        if not str(self.error_dir_name).strip() or "/" in self.error_dir_name or "\\" in self.error_dir_name:
            problems.append("error_dir_name must be a single directory name")
        if not str(self.data_dir_name).strip() or "/" in self.data_dir_name:
            problems.append("data_dir_name must be a single directory name")
        if not str(self.log_dir_name).strip() or "/" in self.log_dir_name:
            problems.append("log_dir_name must be a single directory name")
        if not self.rar_path:
            problems.append("rar_path must be set")
        if self.par2_enabled and not self.par2_path:
            problems.append("par2_path must be set when PAR2 is enabled")
        if problems:
            raise ValueError("Invalid Settings:\n- " + "\n- ".join(problems))

    @property
    def tmp_dir(self) -> Path:
        return self.work_dir / self.tmp_dir_name

    @property
    def error_path(self) -> Path:
        return self.work_dir / self.error_dir_name

    @property
    def data_dir(self) -> Path:
        return self.work_dir / self.data_dir_name

    @property
    def log_dir(self) -> Path:
        return self.work_dir / self.log_dir_name

    @property
    def db_path(self) -> Path:
        return self.data_dir / self.db_filename

    @property
    def lock_path(self) -> Path:
        return self.data_dir / self.lock_filename

    @property
    def status_path(self) -> Path:
        return self.data_dir / self.status_filename

    @property
    def history_path(self) -> Path:
        return self.data_dir / self.history_filename

    @property
    def log_path(self) -> Path:
        return self.log_dir / self.log_filename

    @property
    def groups_csv(self) -> str:
        return ",".join(self.groups)

    def enabled_newznab_targets(self) -> tuple[NewznabTarget, ...]:
        """Targets that should receive nzbadd when the master switch is on."""
        if not self.newznab_enabled:
            return ()
        return tuple(t for t in self.newznab_targets if t.enabled)

    def newznab_apikeys(self) -> list[str]:
        """API tokens for logging scrubbing / secret registration."""
        return [str(t.apikey).strip() for t in self.newznab_targets if str(t.apikey).strip()]

    @property
    def par2_enabled(self) -> bool:
        return bool(self.gen_par2) and int(self.par2_pct) > 0

    def with_work_dir(self, work_dir: Path) -> Settings:
        return replace(self, work_dir=work_dir)
