# 9. Configuration reference (`PyPostX.conf`)

**Canonical** page for every operator setting the bot loads from conf.  
Security / obfuscation constants → [04-security.md](04-security.md).  
RAR / PAR2 / article sizes in depth → [06-rar-par2.md](06-rar-par2.md).  
STAT post-check → [07-post-check.md](07-post-check.md).  
Day-to-day runbook → [03-operations.md](03-operations.md).

This page documents **`PyPostX.conf`** (required at runtime). The committed template is [`PyPostX.conf.example`](../PyPostX.conf.example). Never commit a live conf with real hosts, users, passwords, or personal absolute paths.

---

## How conf is loaded

### File permissions

`PyPostX.conf` holds the NNTP password and the indexer API tokens, so the bot refuses to start unless the file is a real file (not a symlink), owned by the user running the bot, and unreadable for group and others:

```bash
chmod 600 PyPostX.conf
```

### Search order

At start the bot looks for **`PyPostX.conf`** only (never the `.example` file):

1. `./PyPostX.conf` next to the project’s `./pypostx` launcher (project root)
2. `./PyPostX.conf` in the current working directory
3. `~/.config/pypostx/PyPostX.conf`

Override with `./pypostx --conf /path/to/PyPostX.conf`.

If no file is found, or NNTP user/password is empty after load, startup exits with a clear error.

### Syntax

ngPost-style plain text:

```text
# full-line comments
key = value          # inline comments allowed (outside quotes)
[server]             # section header
```

| Rule | Detail |
|------|--------|
| Encoding | UTF-8 |
| Booleans | `true` / `false` (case-insensitive); also `1` / `0`, `yes` / `no`, `on` / `off` |
| Paths | Expanded with `~`; relative paths resolve from the process cwd |
| Lists | `groups` is comma-separated |
| Unknown keys | Rejected at parse time |
| Locked security keys | Rejected if present — see [Locked keys](#locked-keys-rejected-in-conf) |

After every successful parse, `apply_security_lock()` from `src/pypostx/config.py` re-applies the locked security profile (encryption, obfuscation, `0600` file modes). Conf cannot weaken those values.

### Restart required

All conf changes need a process restart. There is no hot-reload.

---

## `[newznab]` block(s) (optional)

Optional NNTmux / newznab-tmux upload after a successful Usenet post. Full guide: [11-newznab-nzbadd.md](11-newznab-nzbadd.md).

- **`[newznab]`** — master switch `enabled = true|false` plus optional defaults (`cat`, `path`, `upload_nfo`, `ssl_verify`, `timeout_sec`). For a **single** indexer you may also set `url` + `apikey` here.
- **`[newznab.name]`** — additional / named indexers (repeat as needed). Inherit defaults from `[newznab]`. Each may set `enabled`, `url`/`host`, `apikey`, `cat`, `path`, `upload_nfo`, `ssl_verify`, `timeout_sec`.

| Key | Meaning |
|-----|---------|
| `enabled` | Master (`[newznab]`) or per-target switch |
| `url` / `host` | Indexer base URL |
| `apikey` / `api_token` / `api_key` | Account API token |
| `cat` / `category` | Optional category echo |
| `path` | Default `/api/v2/nzbadd` |
| `upload_nfo` | Attach scene `*.nfo` when found |
| `ssl_verify` | TLS verify for `https://`; `false` is only accepted for a private/LAN host |
| `allow_plaintext` | Required (`true`) for a plain `http://` target that is not loopback |
| `upload_password_meta` | `false` (default) strips `<meta type="password">` from the uploaded NZB |
| `timeout_sec` / `timeout` | HTTP timeout |

Section roots: `newznab`, `nntmux`, `indexer` (e.g. `[nntmux.local]`). Uploads run only when the master switch is `true` and the target is enabled.

**Transport rules (no silent downgrade).** The `url` must carry an explicit scheme — a bare host is rejected instead of being completed to `http://`. Plain `http://` is allowed without opt-in only for loopback; for any other host set `allow_plaintext = true` and accept that the API token travels unencrypted. Redirects are refused, `http_proxy` / `https_proxy` are ignored, and the response size is capped.

**The password never leaves the machine by accident.** The local NZB keeps its `<meta type="password">` element; the copy sent to the indexer has it removed in memory. If you deliberately want the indexer to receive it, set `upload_password_meta = true` on that target.

---

## `[server]` blocks

Multiple `[server]` blocks are allowed (e.g. a disabled backup provider). **Exactly one** must have `enabled = true`. That block supplies NNTP host, credentials, pool size, and optional `nzbCheck`.

| Key in block | Settings field | Meaning |
|--------------|----------------|---------|
| `host` | `nntp_host` | News server hostname |
| `port` | `nntp_port` | Usually `563` (NNTPS) |
| `ssl` | `nntp_ssl` | TLS on/off (production should keep `true`) |
| `allow_plaintext` | `nntp_allow_plaintext` | Must be `true` before `ssl = false` is accepted |
| `user` | `nntp_user` | AUTHINFO user (required non-empty) |
| `pass` | `nntp_pass` | AUTHINFO password (required non-empty) |
| `connection` / `connections` | `connections` | TLS socket pool size |
| `enabled` | (block only) | Must be `true` on exactly one block; omitted → treated as `true` |
| `nzbCheck` / `nzb_check` | `post_check` | Enable STAT gate after POST ([07](07-post-check.md)) |

**Important — keys after a `[server]` block.**  
A later **operator** key (`threads`, `rar_size`, `post_check_rounds`, `language`, …) **ends** the current server block and is applied globally. Put only the keys in the table above inside `[server]`. Keep post-check tuning, upload, RAR/PAR2, and logging **outside** the block (as in the example file).

```text
[server]
host = news.example.com
…
enabled = true
nzbCheck = true

# ← server block ends here; these are global:
post_check_rounds = 3
threads = 8
rar_size = 500
```

If zero or more than one block is enabled, startup fails with an explicit error naming the hosts.

Production NNTP uses TLS with **certificate verification** (`CERT_NONE` is not used).

---

## Locked keys (rejected in conf)

These names are **not** operator settings. If they appear in `PyPostX.conf`, parse fails. Edit them only in [`src/pypostx/config.py`](../src/pypostx/config.py). Full meanings: [04-security.md](04-security.md).

| Key | Forced by |
|-----|-----------|
| `compress`, `gen_name`, `gen_pass`, `gen_from` | `config.py` |
| `obfuscate`, `msg_id_signature` | `config.py` |
| `length_name`, `length_pass`, `from_local_length` | `config.py` |
| `yenc_line_length`, `yenc_name_min_length`, `yenc_name_max_length` | `config.py` |
| `rar_extra_options`, `rar_no_root_folder` | `config.py` |
| `history_mode`, `db_mode` | Always `0600` (`HISTORY_MODE` / `DB_MODE`) |

If an older live conf still contains `history_mode` / `db_mode`, **remove those lines** or the bot will not start.

---

## Operator key reference

Defaults below match [`PyPostX.conf.example`](../PyPostX.conf.example) / `Settings` unless noted. Aliases in parentheses are accepted at the top level where listed.

### Paths

| Key | Default / example | Meaning |
|-----|-------------------|---------|
| `monitor_dir` | *(required path)* | Drop folder for new releases (scene-style / 0DAY BitTorrent trees, or single files) — see [08-intended-sources.md](08-intended-sources.md) |
| `output_dir` | *(required path)* | Where finished NZB files are written (`nzbpath` / `nzb_path` aliases) |
| `work_dir` | project root (dir of `./pypostx`) | Root for `data/`, `logs/`, `usenet_tmp/`, `usenet_error/` |
| `error_dir_name` | `usenet_error` | Subfolder under `work_dir` for SFV-preflight quarantine |
| `tmp_dir_name` | `usenet_tmp` | Subfolder for per-job workspaces (`tmp_dir` alias) |
| `data_dir_name` | `data` | SQLite, lock, status, history |
| `log_dir_name` | `logs` | Rotating log directory |
| `history_filename` | `pypostx_history.csv` | History CSV name under `data/` |
| `db_filename` | `pypostx.sqlite3` | SQLite DB name |
| `lock_filename` | `pypostx.lock` | Single-instance lock file |
| `status_filename` | `pypostx.status.json` | `--status` JSON |
| `log_filename` | `pypostx.log` | Log file name |

`work_dir` may also be overridden with `./pypostx --work-dir /path`.

### Groups

| Key | Default / example | Meaning |
|-----|-------------------|---------|
| `groups` | `alt.binaries.test,alt.binaries.misc` | Comma-separated newsgroups; every article is posted to **all** listed groups |

### Post-check (STAT)

Master switch is usually `[server] nzbCheck`. Tuning keys are global (outside the server block):

| Key | Default | Meaning |
|-----|---------|---------|
| `post_check` | from `nzbCheck` (else `true`) | Enable presence verify before NZB |
| `post_check_rounds` | `3` | Max verify → repost → re-verify cycles |
| `post_check_delay_sec` | `0` | Sleep before each STAT round |
| `post_check_stat_retries` | `3` | Per-article STAT retries on connection errors |

Details: [07-post-check.md](07-post-check.md).

### Upload / queues

| Key | Default | Meaning |
|-----|---------|---------|
| `threads` (`thread`) | `8` | Parallel posting worker threads |
| `connection` / `connections` | from enabled `[server]` (example `40`) | NNTP TLS pool size |
| `nntp_timeout_sec` | `30` | Socket timeout (seconds) |
| `nntp_max_idle_sec` | `90` | Reconnect pooled sockets idle longer than this |
| `retry` | `5` | Max POST attempts per article (new Message-ID each try) |
| `upload_rounds` | `20` | Max upload pass cycles over remaining articles |
| `upload_round_backoff_sec` | `15` | Sleep between upload rounds |
| `job_queue_max` | `32` | Max jobs waiting in the job queue |
| `article_queue_max` | `64` | Max articles waiting in the uploader queue |
| `prepare_concurrency` | `1` | Prep parallelism (production keeps one RAR/PAR2 at a time) |

### RAR / PAR2 / articles

| Key | Default | Meaning |
|-----|---------|---------|
| `rar_path` | `/usr/bin/rar` | Path to the `rar` binary |
| `rar_size` | `500` | Volume size in **MiB** (`0` = single archive) — not article size |
| `par2_path` | `/usr/bin/par2` | Path to `par2` / ParPar |
| `par2_pct` | `100` | PAR2 recovery percent (`0` = skip) |
| `par2_memory_mb` | `8192` | Memory cap for `par2 -m` (MiB) |
| `gen_par2` | `true` | Master PAR2 switch (also skipped when `par2_pct = 0`) |
| `article_size` | `716800` | Raw bytes per NNTP article (yEnc segment size) |

Deep dive: [06-rar-par2.md](06-rar-par2.md).

### Monitor / cleanup

| Key | Default | Meaning |
|-----|---------|---------|
| `monitor_sec_delay_scan` | `1` | Seconds between monitor directory scans |
| `stability_checks` | `3` | Unchanged scans required before a source is stable |
| `stability_interval_sec` | `1` | Seconds between stability checks |
| `rm_posted` | `true` | Delete original under `monitor_dir` after NZB + `COMPLETED` |
| `sfv_preflight_check` | `true` | Verify scene SFVs before RAR/PAR2/POST (fail → `usenet_error/`) |

### Disk / reconnect / watchdog

| Key | Default | Meaning |
|-----|---------|---------|
| `min_free_bytes` | `2147483648` (2 GiB) | OS headroom that must remain before RAR/PAR2 |
| `disk_space_multiplier` | `2.5` | Multiplier on source size for prep disk estimate |
| `reconnect_initial_sec` | `5` | First NNTP reconnect backoff |
| `reconnect_max_sec` | `300` | Max reconnect backoff |
| `reconnect_jitter_sec` | `2` | Extra random reconnect delay |
| `watchdog_interval_sec` | `10` | Watchdog poll interval |
| `no_progress_sec` | `600` | No article progress this long while posting → stuck recovery |
| `worker_heartbeat_sec` | `120` | Max worker heartbeat age before unhealthy |

Prep gate formula and runtime `ENOSPC` pause: [03-operations.md](03-operations.md) (Disk pause).

### Language / logging

| Key | Default | Meaning |
|-----|---------|---------|
| `language` (`lang`) | `english` | Setting-help pack under [`lang/`](../lang/) |
| `log_level` | `INFO` | `DEBUG` \| `INFO` \| `WARNING` \| `ERROR` (`--fulldebug` forces DEBUG) |
| `log_max_bytes` | `10485760` | Rotate after this many bytes |
| `log_backup_count` | `10` | How many rotated logs to keep |

---

## Language packs

Help texts for operator and security **key names** live in `lang/<name>.conf`. They do **not** translate runtime log lines (logs stay English).

| Pack | File | Aliases |
|------|------|---------|
| English (source) | [`lang/english.conf`](../lang/english.conf) | `en`, `english` |
| German | [`lang/german.conf`](../lang/german.conf) | `de`, `german`, `deutsch` |

```text
language = english
# language = german
# lang = de
```

Unknown pack names fail `Settings.validate()` at startup (lists available packs).  
To add a language: copy `lang/english.conf`, translate values (keep the same keys), add optional aliases in `src/pypostx/language.py`, open a pull request, and add a **Translator** row in the README table.

---

## Validation (startup)

`Settings.validate()` runs after conf load + security lock. Typical failures:

- Empty `nntp_host`, empty groups, invalid port
- `connections` / `threads` / `retry` / size fields out of range
- `language` not in available packs
- Directory name fields containing `/` or `..`
- `par2_path` missing while PAR2 is enabled

Fix the conf and restart; do not try to “patch” locked security keys in conf.

---

## Related

- Operations runbook: [03-operations.md](03-operations.md)
- Security profile: [04-security.md](04-security.md)
- End-to-end pipeline: [02-end-to-end-data-flow.md](02-end-to-end-data-flow.md)
