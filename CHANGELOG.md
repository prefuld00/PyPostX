# Changelog

All notable changes to **PyPostX** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html):

- **MAJOR** (`X.0.0`) — incompatible / architectural changes
- **MINOR** (`x.Y.0`) — new features / meaningful behavior changes (backward compatible)
- **PATCH** (`x.y.Z`) — bug fixes / small improvements

Versions are listed **newest first**.

---

## [1.6.0] — 2026-12-16

### Security
- RAR password is passed on **stdin** instead of argv (`-hp` without value), so it no longer shows up in `/proc/<pid>/cmdline` for every local user; `-cfg-` blocks switch injection via `~/.rarrc` or the `RAR` environment variable.
- Release trees containing **symlinks are rejected** before packing or staging: `rar` and `copytree` used to follow them and would have packed and uploaded the link target's content. `-ol` and `copytree(symlinks=True)` are the second layer.
- The `<meta type="password">` element is stripped from the NZB **in memory** before an indexer upload (any attribute order, self-closing included); the upload fails closed if the element survives. Opt in with `upload_password_meta = true` per target.
- Indexer URLs must carry an explicit scheme; plaintext `http://` to a non-loopback host now requires `allow_plaintext = true`, and `ssl_verify = false` is only accepted for private hosts. No silent downgrade.
- Indexer HTTP: redirects refused, environment proxies ignored, TLS 1.2 floor, response size capped. Logged indexer URLs are reduced to scheme, host and port.
- `nntp_ssl = false` now requires the new `nntp_allow_plaintext = true`; NNTP TLS contexts verify certificates and hostnames with a TLS 1.2 floor.
- NNTP header injection fixed: a poster or newsgroup containing CR/LF could append headers such as `Control: cancel`. Values are now rejected both in `Settings.validate()` and when the article is built; the connection refuses commands with embedded newlines.
- `PyPostX.conf` must not be a symlink, must not be group/world readable (`0600`) and must be owned by the running user, otherwise startup fails.
- Secret scrubbing covers more shapes (URL/JSON/HTML/unicode encodings, `Bearer` tokens, XML elements such as `<password>`); parse errors no longer echo the offending value.
- History CSV cells starting with `=`, `+`, `-` or `@` are quoted so a release name cannot become a spreadsheet formula.

### Fixed
- Subprocess output could be lost: the runner stopped reading as soon as the child had exited, so output still buffered in the pipe was discarded. Under load this made RAR member listings look empty to the verification step. Output is now drained after exit (bounded).
- `_strip_inline_comment` treated a `#` inside a value as the start of a comment, truncating passwords that contain `#`.
- Duplicate keys inside one `[server]` or `[newznab.name]` block are rejected instead of silently taking the last value.

### Added
- `tests/test_security.py` — regression tests for every hardening measure above, including a `/proc/<pid>/cmdline` probe and a local HTTP server for the indexer paths.

### Changed
- `pypostx-newznab` / `newznab_cli.py` is documented as an **indexer connectivity test** only; production uploads still run automatically after Usenet COMPLETED.

## [1.5.29] — 2026-12-16

### Added
- Multiple indexers via `[newznab.name]` (or `[nntmux.name]` / `[indexer.name]`); master `[newznab] enabled` gates all uploads after Usenet COMPLETED.
- CLI in [`src/pypostx/newznab_cli.py`](src/pypostx/newznab_cli.py) (`pypostx-newznab`) for indexer API tests; removed `scripts/newznab_nzbadd.py`. Optional `--target NAME`.

### Changed
- Settings use `newznab_targets` (`NewznabTarget`); single-block `url`/`apikey` under `[newznab]` remains supported.

### Fixed
- Conf without any `[newznab]` block no longer incorrectly treats newznab as enabled (would fail startup validation).

## [1.5.28] — 2026-12-16

### Changed
- Docs [11](docs/11-newznab-nzbadd.md) / [12](docs/12-nntmux-install.md): exact indexer commands to import staged `nzbadd` uploads and populate Manticore so releases show/search on the site; note that Browse can show 0 until the user has direct `view *` permissions (incl. `view other` for Misc).

## [1.5.27] — 2026-12-16

### Added
- Docs: [12-nntmux-install.md](docs/12-nntmux-install.md) — NNTmux (newznab-tmux) install phases, API token / `can_post`, `nzbadd` → import cron so releases appear on the site; cross-linked from [11-newznab-nzbadd.md](docs/11-newznab-nzbadd.md).

## [1.5.26] — 2026-12-16

### Added
- **NNTmux / newznab-tmux `nzbadd`**: after Usenet COMPLETED, optionally POST the NZB (+ scene NFO) to `POST /api/v2/nzbadd` via `[newznab]` in `PyPostX.conf` (`enabled`, `url`, `apikey`, `cat`, …).
- Module [`src/pypostx/newznab.py`](src/pypostx/newznab.py), CLI [`scripts/newznab_nzbadd.py`](scripts/newznab_nzbadd.py), fixtures under `tests/fixtures/newznab/`, tests in `tests/test_newznab.py`.
- Docs: [11-newznab-nzbadd.md](docs/11-newznab-nzbadd.md).

### Note
- Indexer upload failures are logged and do **not** undo COMPLETED. Never commit live `apikey` values.

---

## [1.5.25] — 2026-12-16

### Security
- Moved vulnerability policy to [`docs/SECURITY.md`](docs/SECURITY.md) (reporting, posture tables, residual risks, review log).
- Hardened [`scripts/qbit-hardlink.sh`](scripts/qbit-hardlink.sh) **v1.4.0**: fail-closed `ALLOWED_SOURCE_ROOTS` for `%F`; refuse different-inode replace (no `ln -f`); refuse symlink dest path components; sanitize `..` relpaths; wait for content **before** acquiring the global lock.

### Added
- Docs: full operator conf reference [`09-configuration.md`](docs/09-configuration.md) (search order, `[server]` rules, locked keys, aliases, language packs).

### Changed
- README / CONTRIBUTING / issue template links point at `docs/SECURITY.md`.
- [10-qbittorrent-0day.md](docs/10-qbittorrent-0day.md): document `ALLOWED_SOURCE_ROOTS` and related troubleshooting.
- Docs expansions: health states and host prerequisites in [`03-operations.md`](docs/03-operations.md); NZB structure in [`02-end-to-end-data-flow.md`](docs/02-end-to-end-data-flow.md); SQLite summary in [`05-module-jobs.md`](docs/05-module-jobs.md).
- README languages table: **Translator** column (`prefuld00` for German).

---

## [1.5.24] — 2026-12-16

### Added
- **`scripts/qbit-hardlink.sh`**: on qBittorrent torrent completion, recursively hardlink the finished release into `BASE_TARGET_DIR/<torrent_name>/` (same filesystem; seed data untouched). Invoke as `/path/to/PyPostX/scripts/qbit-hardlink.sh "%N" "%L" "%F"`.
- Docs: [10-qbittorrent-0day.md](docs/10-qbittorrent-0day.md) — English guide for 0DAY BitTorrent tracker + qBittorrent Options → Downloads setup, same-mount rules, PyPostX `monitor_dir` wiring, troubleshooting.

### Changed
- [08-intended-sources.md](docs/08-intended-sources.md) / README: point 0DAY operators at the qBittorrent hardlink helper (torrent client itself stays external).

---

## [1.5.23] — 2026-12-16

### Changed
- Positioning and docs: PyPostX targets **scene-style** and **0DAY BitTorrent tracker** release trees placed into `monitor_dir`; ingest stays operator-side. Canonical page: [08-intended-sources.md](docs/08-intended-sources.md).
- README / architecture / operations / FAQ: clarified that the bot only packs and posts (no remote download client in-tree until the qBittorrent hardlink helper in 1.5.24).

### Note
- Place finished scene-style folders (payload + `*.sfv`) into `monitor_dir` yourself. Incomplete trees still fail SFV into `usenet_error/`.

---

## [1.5.22] — 2026-10-08

### Added
- **Language packs** under `lang/` (`english`, `german`), selectable via `language` / `lang` in `PyPostX.conf` (help texts only; runtime logs stay English). Further languages via pull request.
- **GitHub packaging**: badges, “What it does”, security policy (now [`docs/SECURITY.md`](docs/SECURITY.md)), [`CONTRIBUTING.md`](CONTRIBUTING.md), and issue/PR templates under `.github/`.
- **Project logo** ([`assets/logo.jpg`](assets/logo.jpg)) and upload screenshot ([`assets/upload-progress.jpg`](assets/upload-progress.jpg)) in the README.
- Docs: operator failure table and `--status` / history CSV fields in [`03-operations.md`](docs/03-operations.md).
- Docs: crypto-payable Usenet examples and more VPN examples in [`04-security.md`](docs/04-security.md).
- `PyPostX.conf.example`: `post_check_rounds` / `post_check_delay_sec` / `post_check_stat_retries`; optional `work_dir` / `error_dir_name`; clearer security / `config.py` warning.

### Changed
- **`history_mode` / `db_mode` locked to `0600`** in `config.py` (rejected if set in `PyPostX.conf`).
- Docs renumbered continuously **01–08** at the time (gap closed after removed ngPost inspiration doc); later extended with 09–10 and `SECURITY.md` — see 1.5.23–1.5.25.
- RAR password docs corrected: stored in SQLite, history CSV, **and** NZB `<meta type="password">` (not history-only).
- Conf header / README: supported languages and PR guidance for new packs.

### Fixed
- **Conf loader**: operator keys after a `[server]` block (e.g. `threads`, `rar_size`, `post_check_*` in the example) were ignored; they now end the server block and apply globally.

### Note
- Remove `history_mode` / `db_mode` from any live `PyPostX.conf` or startup rejects them as locked security settings.

---

## [1.5.21] — 2026-09-23

### Fixed
- **Disk full (`ENOSPC`) no longer crashes or floods the log during upload**: atomic status writes clean up temp files without nested close exceptions; status I/O and upload progress callbacks never invalidate a successful POST; log handlers swallow disk-full emit errors.
- **Runtime disk pause**: when status/SQLite/log writes hit `ENOSPC` (or free space drops below a 64 MiB runtime reserve on `data/` / `logs/` / `usenet_tmp/`), health becomes `PAUSED`, posting waits and polls every 5 s, then resumes automatically once space returns. Prep-time `PREPARATION_PAUSED` (source×multiplier + `min_free_bytes`) is unchanged.

### Changed
- Docs / FAQ: document provider-side **`Injection-Info` / `X-Trace`** tracing — client obfuscation does not hide the NNTP posting account; cite public Eweka/BREIN disclosure reporting; note operator-side crypto billing + VPN as out-of-band controls ([04-security.md](docs/04-security.md), README FAQ).
- Docs: removed `docs/03-ngpost-inspiration.md` (PyPostX is a separate product; brief credit remains in the README / FAQ).

### Note
- Free space yourself (tmp/logs); the bot does not delete user data to recover disk. See [03-operations.md](docs/03-operations.md) (Disk pause).

---

## [1.5.20] — 2026-09-20

### Added
- **`PyPostX.conf`** (ngPost-style `key = value`): operator settings — paths, groups, NNTP, connections/threads, RAR/PAR2 sizes, monitor, disk gate, post-check, log level. Template: `PyPostX.conf.example` (committed); live `PyPostX.conf` is gitignored.
- **`src/pypostx/conf_loader.py`**: parse conf; ngPost-style `[server]` blocks with `enabled` (exactly one must be true); `nzbCheck` → `post_check`; reject attempts to disable security flags.

### Changed
- **`config.py` is security-only** (obfuscation / encrypted RAR flags). Operator fields live in `PyPostX.conf`; the `Settings` dataclass moved to `src/pypostx/settings.py` (internal defaults for tests — do not edit for production).
- **Security locks** are force-applied via `apply_security_lock` after every conf load. Cannot be disabled from `PyPostX.conf`.
- CLI loads settings from conf (`./pypostx`, optional `--conf PATH`).
- Documented defaults aligned with code: `log_level` default **INFO**, `rar_size` **500**, `par2_memory_mb` **8192** (`-m8192`). Pipeline docs use `monitor_dir` / `output_dir` from conf.

### Note
- Never commit live NNTP credentials or personal paths.

---

## [1.5.19] — 2026-09-17

### Added
- **Configurable log verbosity** via `Settings.log_level` (`DEBUG` | `INFO` | `WARNING` | `ERROR`). Default is `INFO` (normal activity). `./pypostx --fulldebug` forces `DEBUG` and shows the full operational trace.
- Startup fails fast when NNTP username/password are empty (clear stderr message before the engine starts).

### Changed
- **Runtime paths**: `work_dir` defaults to the project directory that contains `./pypostx`. `usenet_tmp/`, `data/`, `logs/`, and SFV-fail quarantine (`error_dir_name` → `usenet_error/`) are derived from `work_dir`. Monitor and NZB output remain independently configurable (`monitor_dir`, `output_dir`).
- Removed unused `Settings.home` (it was never read by the runtime).
- Job-queue backpressure (`Job queue full; will retry enqueue…`) is **not** logged on normal runs. It is emitted only under `--fulldebug`, so a full queue no longer spams the terminal or rotating log.
- systemd unit template uses placeholder `User` / paths; document `log_level` in the README and operations docs.

### Note
- Do not commit live NNTP credentials or personal filesystem paths. Edit only `src/pypostx/config.py` locally; rotate any password that was previously stored in a shared tree. Public docs must use placeholders only.

---

## [1.5.18] — 2026-09-16

### Fixed
- **Multi-volume RAR member listing**: `rar vb` on `*.part01.rar` only returns files whose headers start in volume 1. Scene releases with many `*.rar` / `*.rNN` payloads were packed correctly, but the SFV basename gate saw an incomplete list (e.g. missing `*.r00`) and failed closed. `list_rar_members` now aggregates unique members across **all** volumes before layout/SFV checks.

---

## [1.5.17] — 2026-09-16

### Added
- **NNTP STAT post-check** (`Settings.post_check`, default `True`): after every article reports `POST` 240 and **before** NZB write or workspace/original deletion, confirm each Message-ID with `STAT <Message-ID>` on the posting server (Nyuu-style presence check).
  - **223** → present; **430** → missing: mark article `PENDING`, clear Message-ID, repost with a **new** Message-ID via the normal uploader.
  - Up to `post_check_rounds` (default 3) verify/repost cycles; optional `post_check_delay_sec`; per-STAT connection retries via `post_check_stat_retries`.
  - Job state `POST_VERIFYING` while the gate runs. Failure → `FAILED` (RAR/PAR2 workspace and original kept).
- Docs: [07-post-check.md](docs/07-post-check.md); end-to-end flow, architecture invariant, ngPost inspiration note, README.

### Note
- STAT verifies **presence** on the posting server, not article body integrity or download-side SFV/SABnzbd behavior. Disable with `post_check = False` in `config.py`.

---

## [1.5.16] — 2026-09-16

### Added
- **SFV preflight integrity gate** (`Settings.sfv_preflight_check`, default `True`): after the monitor marks a source stable and before any RAR/PAR2/POST, verify scene SFVs (pure-Python CRC32, `cksfv -g` semantics — entries relative to the SFV directory). Folder jobs require ≥1 `*.sfv`; all SFVs are checked; extra non-listed files are allowed. Single-file jobs without a sibling SFV that references the file skip the check (non-scene).
- On SFV failure: no RAR, no PAR2, no NNTP/articles/NZB, source not deleted — whole folder or single file moved to `Settings.error_path` (`usenet_error/` by default) with collision-safe `Name__error_NNN` suffixes. Job state `ERROR` (or `FAILED` + `ERROR_MOVE_FAILED` if relocation fails).
- TOCTOU guard: fingerprints (size/mtime/CRC) from SFV pass are re-checked immediately before RAR create.

### Note
- Disable with `sfv_preflight_check = False` in `config.py` to restore the previous prepare path. SABnzbd `deobfuscate_final_filenames` (see 1.5.14) remains a download-side concern and is unrelated to this upload gate.

---

## [1.5.15] — 2026-09-15

### Fixed
- Pool **preflight** no longer spam-logs 40× `Reconnected conn#…` at INFO; one summary line instead (per-conn success stays DEBUG).

---

## [1.5.14] — 2026-09-15

### Fixed
- **yEnc hardened (fail closed)** so Usenet roundtrips cannot silently corrupt article bytes:
  - TAB/SPACE (`0x09`/`0x20`) are **always** escaped (not only at line edges).
  - Lines **never exceed** `yenc_line_length` (pre-wrap before an escape that would overflow) — survives both trailing-whitespace strip and truncate-to-128 peers.
  - Every article body is **verified** before POST: local decode + strip-WS decode + truncate decode must equal the source bytes, or the job fails instead of uploading bad data.

### Note
- Scene SFV failures of the form `01-….mp3  No such file or directory` after SABnzbd (CRC of the media file still matches the SFV) are usually **not** an uploader/yEnc defect. SABnzbd **`deobfuscate_final_filenames=1`** renames the large file to the NZB/job basename after unpack. For **scene music** with track-style SFV names (`01-….mp3`), set `deobfuscate_final_filenames = 0` (Config → Switches). For **scene movies**, you typically do **not** need to change this — video/release names already match what SFV expects, so Deobfuscate does not break those checks the same way.

---

## [1.5.13] — 2026-09-15

### Fixed
- **COMPLETED is final**: history/workspace cleanup errors after NZB write no longer roll the job back to FAILED.
- Recovery heals `FAILED` + all SUCCESS + existing NZB → `COMPLETED`.
- Monitor `forget()` on FAILED/COMPLETED so a fixed source can be rediscovered without restarting the bot.
- `compress=False` rejects folder sources (fail closed; nested staged files were invisible to the uploader).
- NNTP response lines capped at 1 MiB (hostile/broken servers).
- Non-obfuscated Subject strips CR/LF from filenames (header-injection hardening).
- NZB Message-ID parsing no longer uses `xml.etree` (avoids XXE surface; regex on own NZBs).

---

## [1.5.12] — 2026-09-15

### Fixed
- **Crash recovery**: FAILED jobs with all articles SUCCESS but missing NZB resume at `GENERATING_NZB` (finalize-only) instead of staying dead.
- **Article plan**: re-prep rebuilds the plan when on-disk payload sizes/names no longer match; refuses (fail closed) if SUCCESS articles already exist against a changed payload.
- **POST_PARTIAL** is kept durable (no longer overwritten to FAILED by the outer exception handler).
- Workspace `archive_name` and upload file names reject path traversal / separators.
- Runtime archive passwords are registered with the log secret scrubber.
- Subprocess stdout retained for RAR/PAR2 is capped (~256 KiB) to avoid RAM growth on long runs.

---

## [1.5.11] — 2026-09-15

### Fixed
- **yEnc soft-escape for TAB/SPACE at end of line** was dead (`column - 1 == maxwidth` never matched). Encoded lines could end with literal SPACE/TAB; NNTP/peers that strip trailing whitespace corrupted article bytes → intermittent SFV failures after download (local encode/decode still looked fine).
- Also soft-escape TAB/SPACE on the **last byte** of a short final line.

---

## [1.5.10] — 2026-09-15

### Fixed
- Watchdog no longer reports **STUCK** during long RAR/PAR2 runs (article progress only applies while posting).
- STUCK log spam debounced; recovery kicks NNTP reconnect instead of only flipping health.
- Idle NNTP sockets older than `nntp_max_idle_sec` (default 90s) are refreshed on acquire and via pool **preflight** before upload — avoids provider “connection closed while reading response” after long prep.
- Article retries back off and wait for a healthy pool on connection-drop errors instead of burning all attempts in seconds.
- Pool backoff is no longer cleared by a single lucky reconnect while many sockets are still down.

---

## [1.5.9] — 2026-09-15

### Added
- Monitor accepts **top-level folders** as well as files. A folder job uploads the whole tree (any depth of files/subfolders) as one RAR/PAR2/NZB, preserving the folder structure (`rar -ep1 -r`).
- A single file in `usenet_upload/` is still packed flat (no extra wrapper folder). NZB name = folder or file basename + `.nzb`.

---

## [1.5.8] — 2026-09-14

### Fixed
- RAR/PAR2 progress shows an accurate live **ETA** for the full create time (no stuck `ETA 3s` / `ETA --` / fake `0s`).
- **Processing**: ETA from recent percent rate, including the remaining write half of the job.
- **Writing recovery**: ETA from measured `.par2` growth vs expected recovery size (`PAR2_PCT` × RAR payload).
- **RAR**: ETA from volume byte growth vs source size.
- `elapsed` refreshes every second while work continues.

---

## [1.5.7] — 2026-09-14

### Security
- With `obfuscate=True`, every article gets a fresh random yEnc `name=` (32–62 chars, **no extension**). Indexers can no longer group segments by filename; reassembly requires the NZB Message-ID list. NZB `<file subject>` still carries the real archive names for SABnzbd/NZBGet.

---

## [1.5.6] — 2026-09-14

### Fixed
- After an NNTP outage the pool refills in the background up to `connections` (40). Upload continues on the first live sockets; leftover connections are no longer left permanently down. Logs show `x/40 up` instead of repeating `32 still down`.

---

## [1.5.5] — 2026-09-14

### Changed
- Jobs run strictly one file at a time: RAR → PAR2 → upload → NZB, then the next source file. A second ISO is no longer prepared while the first is still uploading.

---

## [1.5.4] — 2026-09-14

### Fixed
- A dropped NNTP session no longer schedules 40 separate 300 s backoffs or burns article retries in a few seconds. The pool backs off once, reconnects the whole set when due, and workers wait for a live connection instead of failing attempts 1–5 immediately.

---

## [1.5.3] — 2026-09-14

### Fixed
- RAR/PAR2 progress is a single live bar. The same bar is no longer also printed as an INFO line, and other log messages no longer sit on the bar row.

---

## [1.5.2] — 2026-09-14

### Fixed
- Ctrl+C / SIGTERM now fully stops the process: RAR and PAR2 children are killed immediately, NNTP sockets are closed without waiting on `QUIT`, and a second interrupt (or an 8-second watchdog) forces `os._exit` so shutdown cannot hang.

---

## [1.5.1] — 2026-09-14

### Fixed
- Changing values in `src/pypostx/config.py` now actually takes effect. `compress`, `gen_name`, `gen_pass`, `stability_interval_sec`, `worker_heartbeat_sec`, and `tmp_dir_name` were defined but unused.
- Invalid settings (zero connections, negative PAR2 percent, empty host, …) fail at startup instead of running with a silent broken profile.

### Changed
- `compress=False` copies the original file into the workspace and skips RAR. PAR2 (if enabled) is built over that payload.
- `gen_name=False` names the workspace from the sanitized source stem instead of a random 50-character string.
- `gen_pass=False` omits the RAR `-hp` password.
- While files are pending stability, the monitor sleeps `stability_interval_sec`; idle scans keep `monitor_sec_delay_scan`.
- Watchdog worker-stall detection uses real last activity and `worker_heartbeat_sec`.

---

## [1.5.0] — 2026-09-14

### Changed
- RAR and PAR2 prep pipeline tightened (inspired by ngPost’s logical order): RAR first, validate, then PAR2 recovery over that finished RAR set, then NNTP articles.
- Long-running RAR/PAR2 use `asyncio.create_subprocess_exec` (via `processes.run_process`) so progress is read without blocking the monitor, watchdog, or NNTP threads.
- Preparation job states are granular: `RAR_CREATING` → `RAR_VALID` → `PAR2_CREATING` → `PREPARATION_COMPLETE`. Older SQLite names (`PREPARING`, `ARCHIVED`, `PAR2`, `READY_TO_POST`) still resume.

### Fixed
- `RAR_SIZE`, `PAR2_PCT`, and `article_size` are enforced as three separate mechanisms (RAR volumes vs PAR2 parity vs Usenet articles).
- `PAR2_PCT=0` (or `gen_par2=false`) skips PAR2 instead of always generating recovery files.
- Split archives (`-vNm` → `*.partN.rar`) are discovered and PAR2’d as a set; validation uses `rar t` / `par2 v`.

---

## [1.4.1] — 2026-09-14

### Added
- When a new file appears in the monitor folder, the terminal logs `NEW incoming <filename>` immediately (before the stability wait).

---

## [1.4.0] — 2026-09-14

### Added
- Live **0–100% progress bars** for RAR and PAR2 generation on a TTY, with elapsed time and a smoothed, slightly conservative ETA.
- PAR2 maps `Constructing` + `Processing` onto one overall percentage so the bar does not reset mid-job.
- `--status` and `data/pypostx.status.json` include `prep_percent`, `prep_eta_sec`, and `prep_phase` while preparation is running.

---

## [1.3.3] — 2026-09-14

### Fixed
- Status file writes no longer collide on a shared `pypostx.status.json.tmp`. Concurrent scheduler/startup updates use unique temp files, so `FileNotFoundError` during `os.replace` is gone.

---

## [1.3.2] — 2026-09-14

### Fixed
- Starting `./pypostx` now creates the runtime folders if they are missing: `usenet_upload/`, `nzb2/`, `usenet_tmp/`, `data/`, and `logs/`.

---

## [1.3.1] — 2026-09-14

### Changed
- **Local test paths** now live inside the project directory instead of the user home:
  - Monitor: `<project>/usenet_upload/`
  - NZB output: `<project>/nzb2/`
  - Work/tmp/data/logs: `<project>/` (`usenet_tmp/`, `data/`, `logs/`)
- Previous home-based defaults (`~/usenet_upload`, `~/Desktop/nzb2`, `Path.cwd`) remain in `config.py` as comments so they can be restored for production.

---

## [1.3.0] — 2026-09-14

### Changed
- **Full source-tree restoration** after an accidental project wipe. Behavior is rebuilt from the last production bytecode and the master production specification (with ideas inspired by ngPost).
- Version metadata, packaging, systemd unit, tests, and `/docs` documentation are present again so `./pypostx` is a complete, runnable tree.

### Fixed
- Operators can check out this tree and run unit, integration, crash-recovery, and end-to-end restore tests without missing modules.

### Notes
- Persistent SQLite / workspace recovery semantics are unchanged: incomplete jobs resume; orphan workspaces are quarantined, never auto-deleted.
- NNTP credentials remain the last configured production values (never logged).

---

## [1.2.0] — 2026-09-13

### Added
- **RAR-first file ordering** for upload planning and NZB generation so SABnzbd and similar
  clients show the archive before PAR2 volumes.
  - Workspace discovery order: `.rar` → main `.par2` → `*.vol*.par2`
  - NZB `<file>` entries follow the same order (not pure alphabetical, which put `.par2` first)

### Changed
- NZB subject / file list presentation is clearer for multi-file posts that include both
  encrypted RAR and 100% PAR2 recovery sets.

### Notes
- Existing NZBs created before this version keep their original file order.
- New posts benefit automatically after restarting the bot process.

---

## [1.1.1] — 2026-09-13

### Fixed
- **PAR2 crash recovery**: if a previous run left incomplete `*.par2` artifacts
  (for example an empty main `.par2` plus partial volumes), `par2 c` could fail with
  “Par2 file already exists”.
  - Stale `{archive_name}*.par2` files in the job workspace are removed before regenerating.
- Reduced risk of duplicate failed/active jobs after interrupted PAR2 on large sources.

### Changed
- Safer resume path after SIGTERM/restart during long PAR2 generation on multi‑GB files.

---

## [1.1.0] — 2026-09-13

### Changed
- **NZB output filename** now uses the **original source basename** instead of the
  random 50-character archive name.
  - Example: `debian-12.0.0-amd64-netinst.iso.nzb`
  - Usenet article obfuscation is unchanged: subjects / Message-IDs / RAR names remain random.
- Clarifies the split between:
  - **Local NZB naming** (human-readable original name)
  - **On-Usenet identity** (obfuscated; NZB is required to reassemble)

### Security / privacy
- Original filenames still do not appear in Usenet article headers when obfuscation is enabled.
  Only the NZB file on disk uses the original name for operator convenience.

---

## [1.0.1] — 2026-09-13

### Fixed
- **`--status` went stale during long uploads**: the status JSON was mainly written from the
  idle scheduler loop, so while posting thousands of articles the status file could remain
  frozen (for example uptime stuck near startup).
  - Upload progress callbacks now refresh `data/pypostx.status.json` about every 2 seconds.
  - Status includes current job id / current article during posting.

### Changed
- Operators can rely on `./pypostx --status` during active NNTP posting, not only while idle.

---

## [1.0.0] — 2026-09-13

Initial production release of **PyPostX**, a Linux 24/7 Usenet upload bot with an
invisible / obfuscated posting workflow (**inspired by** ngPost, not a compatible clone).

### Added — Core workflow
- Directory monitor on `~/usenet_upload` with stability detection (size + mtime).
- Per-job isolated workspace under `usenet_tmp/<50-char-random-name>/`.
- Encrypted RAR creation via `/usr/bin/rar` with `-hp` (header + data password).
- Random archive name length **50** and password length **99** (`secrets`).
- PAR2 generation at **100%** redundancy (`par2 c -l -m1024 -r100`).
- Article segmentation at **716800** bytes raw (NNTP article size).
- Correct yEnc encoding (line length 128, escapes, CRC32, CRLF, terminating `.`).
- Article header obfuscation (ideas inspired by ngPost):
  - Subject = UUID (Id128)
  - Message-ID = `<uuid@PyPostX>` (`MSG_ID_SIGNATURE = "PyPostX"`)
  - Random `From` per article when obfuscating (`…@PyPostX.com`)
- NNTP over TLS (port 563) with certificate verification enabled.
- Connection pool (**40**) and posting workers (**8**).
- Per-article retry (**5**) with a **new Message-ID** on every attempt.
- Atomic NZB write (temp + fsync + rename) containing **only successful** Message-IDs.
- Optional NZB password meta from the RAR password.
- CSV history with restrictive file mode.
- SQLite persistent state (WAL, foreign keys, busy timeout) for jobs and articles.
- Crash / reboot recovery from SQLite + workspace artifacts.
- Orphan workspace quarantine (never auto-delete unknown folders).
- Disk-space gate before RAR/PAR2 (`PREPARATION_PAUSED` behavior).
- Exponential reconnect backoff with jitter for server outages.
- Internal watchdog / no-progress distinction (idle vs stuck).
- Graceful shutdown on SIGTERM/SIGINT.
- Single-instance lock.
- Rotating logs with secret scrubbing (NNTP / RAR passwords never logged).
- CLI: `./pypostx`, `--version`, `--status`, `--fulldebug`, `--work-dir`.
- systemd unit example under `systemd/pypostx.service`.

### Added — Fixed production defaults (in code)
- Monitor: `~/usenet_upload`
- NZB output: `~/Desktop/nzb2`
- Groups: `alt.binaries.test,alt.binaries.misc`
- Server: TLS NNTP on port 563 (configure host/user/pass locally; never commit secrets)
- `RM_POSTED = true` (original deleted only after COMPLETED + NZB finalized)
- `rar_size = 0` (no RAR volume split; article split remains 716800)
- Obfuscation / `GEN_FROM` / compress / gen name / pass / par2 enabled

### Added — Tests
- Unit tests: randomness, yEnc, article planning, obfuscation, NZB, SQLite, RAR/PAR2 argv.
- Integration tests: fake NNTP TLS server, auth, POST, retry Message-IDs, reconnect.
- End-to-end / crash tests: RAR+PAR2+upload+NZB+restore SHA256, recovery scenarios.

### Notes on splitting (important)
- **`article_size = 716800`**: automatic split of each on-disk file into Usenet articles
  during upload. Does **not** create multiple `.rar` files.
- **`rar_size = 0`**: one encrypted RAR archive per job (may be many GB). Optional
  RAR volume splitting is available by setting `rar_size` to e.g. `100` (MB).

---

## Version map (summary)

| Version | Type | Summary |
|--------:|------|---------|
| 1.5.26 | Patch | NNTmux `[newznab]` nzbadd after Usenet success + CLI/docs/fixtures |
| 1.5.25 | Patch | `docs/SECURITY.md` + `09-configuration.md`; harden `qbit-hardlink.sh` v1.4.0 |
| 1.5.24 | Patch | `qbit-hardlink.sh` + qBittorrent 0DAY guide → hardlink into `monitor_dir` |
| 1.5.23 | Patch | Docs: scene-style / 0DAY BitTorrent → `monitor_dir` (operator-side ingest) |
| 1.5.22 | Patch | Language packs EN/DE; conf keys after `[server]`; locked history/db modes; GitHub packaging |
| 1.5.21 | Patch | ENOSPC / runtime disk pause; Injection-Info docs; removed ngPost inspiration doc |
| 1.5.20 | Patch | `PyPostX.conf` + conf_loader; security-only `config.py`; defaults doc fix |
| 1.5.19 | Patch | Configurable `log_level` (default INFO); queue-full log only with `--fulldebug`; work_dir-relative error/tmp paths |
| 1.5.18 | Patch | Multi-volume RAR: aggregate `rar vb` across all parts for SFV/layout gates |
| 1.5.17 | Patch | NNTP STAT post-check after upload; repost missing Message-IDs before NZB/cleanup |
| 1.5.16 | Patch | SFV preflight gate before RAR/PAR2/POST; fail → `error_path` (no upload) |
| 1.5.15 | Patch | NNTP pool preflight: one reconnect summary instead of 40× INFO spam |
| 1.5.14 | Patch | yEnc fail-closed (always escape TAB/SPACE, line cap, verify before POST); Note: SABnzbd `deobfuscate_final_filenames` vs scene-music SFV |
| 1.5.13 | Patch | COMPLETED final; recovery/monitor heal; compress=False rejects folders; NNTP/NZB hardening |
| 1.5.12 | Patch | Crash recovery to GENERATING_NZB; article-plan fail-closed; POST_PARTIAL durable |
| 1.5.11 | Patch | yEnc end-of-line TAB/SPACE soft-escape fixed (was dead) |
| 1.5.10 | Patch | Watchdog/STUCK during RAR/PAR2; idle NNTP refresh; smarter article/pool backoff |
| 1.5.9 | Patch | Monitor folders as one job (full tree); files stay flat; one NZB each |
| 1.5.8 | Patch | Accurate RAR/PAR2 ETA (percent + byte growth; no stuck 3s / ETA --) |
| 1.5.7 | Patch | Per-article random yEnc `name=` (no extension); NZB-only discoverability |
| 1.5.6 | Patch | Refill NNTP pool in the background after outage; log `x/40 up` |
| 1.5.5 | Patch | One file at a time: prepare (RAR/PAR2) then upload, then the next file |
| 1.5.4 | Patch | NNTP pool: one backoff per outage, reconnect the set, do not burn article retries |
| 1.5.3 | Patch | Single live RAR/PAR2 progress bar (no duplicate INFO line) |
| 1.5.2 | Patch | Ctrl+C / SIGTERM fully terminates the process and child RAR/PAR2 jobs |
| 1.5.1 | Patch | Settings in `config.py` are validated and actually applied (`compress` / `gen_name` / `gen_pass` / intervals) |
| 1.5.0 | Minor | RAR/PAR2 mechanics (inspired by ngPost): asyncio subprocesses, volumes vs articles, skip PAR2 at 0% |
| 1.4.1 | Patch | Log `NEW incoming <filename>` when a file is first seen |
| 1.4.0 | Minor | RAR/PAR2 progress bar with realistic ETA |
| 1.3.3 | Patch | Concurrent status-file write no longer fails on `.tmp` replace |
| 1.3.2 | Patch | Create runtime folders on script start |
| 1.3.1 | Patch | In-repo test paths (monitor/NZB/tmp under the project) |
| 1.3.0 | Minor | Full source restoration after accidental wipe |
| 1.2.0 | Minor | RAR-first NZB / workspace ordering for SABnzbd |
| 1.1.1 | Patch | PAR2 stale-artifact recovery fix |
| 1.1.0 | Minor | NZB filename = original source name |
| 1.0.1 | Patch | Live `--status` updates during upload |
| 1.0.0 | Major | Initial production release |

---

[1.5.26]: https://github.com/local/PyPostX/releases/tag/v1.5.26
[1.5.25]: https://github.com/local/PyPostX/releases/tag/v1.5.25
[1.5.24]: https://github.com/local/PyPostX/releases/tag/v1.5.24
[1.5.23]: https://github.com/local/PyPostX/releases/tag/v1.5.23
[1.5.22]: https://github.com/local/PyPostX/releases/tag/v1.5.22
[1.5.21]: https://github.com/local/PyPostX/releases/tag/v1.5.21
[1.5.20]: https://github.com/local/PyPostX/releases/tag/v1.5.20
[1.5.19]: https://github.com/local/PyPostX/releases/tag/v1.5.19
[1.5.18]: https://github.com/local/PyPostX/releases/tag/v1.5.18
[1.5.17]: https://github.com/local/PyPostX/releases/tag/v1.5.17
[1.5.16]: https://github.com/local/PyPostX/releases/tag/v1.5.16
[1.5.15]: https://github.com/local/PyPostX/releases/tag/v1.5.15
[1.5.14]: https://github.com/local/PyPostX/releases/tag/v1.5.14
[1.5.13]: https://github.com/local/PyPostX/releases/tag/v1.5.13
[1.5.12]: https://github.com/local/PyPostX/releases/tag/v1.5.12
[1.5.11]: https://github.com/local/PyPostX/releases/tag/v1.5.11
[1.5.10]: https://github.com/local/PyPostX/releases/tag/v1.5.10
[1.5.9]: https://github.com/local/PyPostX/releases/tag/v1.5.9
[1.5.8]: https://github.com/local/PyPostX/releases/tag/v1.5.8
[1.5.7]: https://github.com/local/PyPostX/releases/tag/v1.5.7
[1.5.6]: https://github.com/local/PyPostX/releases/tag/v1.5.6
[1.5.5]: https://github.com/local/PyPostX/releases/tag/v1.5.5
[1.5.4]: https://github.com/local/PyPostX/releases/tag/v1.5.4
[1.5.3]: https://github.com/local/PyPostX/releases/tag/v1.5.3
[1.5.2]: https://github.com/local/PyPostX/releases/tag/v1.5.2
[1.5.1]: https://github.com/local/PyPostX/releases/tag/v1.5.1
[1.5.0]: https://github.com/local/PyPostX/releases/tag/v1.5.0
[1.4.1]: https://github.com/local/PyPostX/releases/tag/v1.4.1
[1.4.0]: https://github.com/local/PyPostX/releases/tag/v1.4.0
[1.3.3]: https://github.com/local/PyPostX/releases/tag/v1.3.3
[1.3.2]: https://github.com/local/PyPostX/releases/tag/v1.3.2
[1.3.1]: https://github.com/local/PyPostX/releases/tag/v1.3.1
[1.3.0]: https://github.com/local/PyPostX/releases/tag/v1.3.0
[1.2.0]: https://github.com/local/PyPostX/releases/tag/v1.2.0
[1.1.1]: https://github.com/local/PyPostX/releases/tag/v1.1.1
[1.1.0]: https://github.com/local/PyPostX/releases/tag/v1.1.0
[1.0.1]: https://github.com/local/PyPostX/releases/tag/v1.0.1
[1.0.0]: https://github.com/local/PyPostX/releases/tag/v1.0.0
