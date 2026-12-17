# 3. Operations

Day-to-day runbook: prerequisites, conf gate, CLI, systemd, disk pause, recovery.  
Index: [docs/README.md](README.md) · Full conf key list: [09-configuration.md](09-configuration.md) · Security: [04-security.md](04-security.md)

## Host prerequisites

| Requirement | Why |
|-------------|-----|
| Linux | Designed for systemd / screen 24/7 hosts |
| Python **3.11+** | Runtime (stdlib only; no PyPI deps required for the bot itself) |
| `rar` | Encrypted volumes when `COMPRESS` is on (locked default) |
| `par2` (or ParPar) | Recovery set when `gen_par2` / `par2_pct` enable PAR2 |
| GNU `screen` | Optional but used by the shipped `systemd/pypostx.service` |
| NNTP account | TLS posting provider (credentials only in local `PyPostX.conf`) |

Fresh Debian/Ubuntu install:

```bash
./install.sh              # apt: python3, venv, rar, par2 + editable package
./install.sh --dev        # also pytest extras for contributors
./install.sh --system-only   # host packages only
```

Without apt, install `python3` (≥3.11), `rar`, and `par2` yourself, then create a venv and install the project editable from `pyproject.toml`. Point `rar_path` / `par2_path` in conf at the binaries.

Intended release sources (scene-style / 0DAY BitTorrent): [08-intended-sources.md](08-intended-sources.md).

## Config required to start

`./pypostx` loads **`PyPostX.conf` only**. The committed template `PyPostX.conf.example` is never read at runtime.

1. Copy or rename: `PyPostX.conf.example` → `PyPostX.conf` (prefer `cp` so the example stays available).
2. Edit paths, `[server]`, groups, etc. (every key: [09-configuration.md](09-configuration.md)).
3. Start the bot.

If `PyPostX.conf` is missing, startup fails with a clear error (searched: project root, cwd, `~/.config/pypostx/`). Empty NNTP `user` / `pass` after load also exits.

**Language packs** (`language = english` / `german`) affect setting-help texts only; runtime logs stay English. Details: [09-configuration.md](09-configuration.md#language-packs).
## CLI

```bash
./pypostx                 # start (requires PyPostX.conf)
./pypostx --conf /path/to/PyPostX.conf
./pypostx --version
./pypostx --status
./pypostx --fulldebug     # verbose DEBUG logging (full operational trace)
./pypostx --work-dir /path
```

Operator settings live in **`PyPostX.conf`**. Security/obfuscation is locked in `src/pypostx/config.py`.

### Logging

| Mode | Behavior |
|------|----------|
| Default (`Settings.log_level = "INFO"`) | Normal activity: monitor, jobs, prep, completion |
| `log_level = "WARNING"` / `"ERROR"` | Quieter: problems only |
| `log_level = "DEBUG"` or `./pypostx --fulldebug` | Full trace (incl. queue backpressure) |

Job-queue backpressure (`Job queue full; will retry enqueue…`) is **not** written on normal runs. It appears only under `--fulldebug`. Retries still happen silently.

Rotating file log: `work_dir/logs/pypostx.log` (`log_max_bytes` × `log_backup_count`).

### Runtime directories

On start, missing directories are created:

| Path | Role |
|------|------|
| `monitor_dir` | Drop folder for uploads (configurable) |
| `output_dir` | NZB output (configurable) |
| `work_dir/usenet_error/` | SFV-preflight failures (`error_dir_name`) |
| `work_dir/usenet_tmp/` | Per-job RAR/PAR2 workspaces |
| `work_dir/data/` | SQLite, lock, status, history |
| `work_dir/logs/` | Rotating logs |

By default `work_dir` is the directory that contains `./pypostx`. Override with `--work-dir` or `Settings.work_dir`.

Feeding `monitor_dir`: [08-intended-sources.md](08-intended-sources.md).

### `--status`

`./pypostx --status` reads `data/pypostx.status.json` (mode `0600`). Passwords are never included. RAR and PAR2 also print a live 0–100% bar on the terminal (elapsed time and ETA).

| Field | Meaning |
|-------|---------|
| `health` | See [Health states](#health-states) below |
| `jobs_queued` | `QUEUED` plus `PREPARATION_PAUSED` |
| `jobs_active` | RAR/PAR2 prep, posting, or NZB write. Omits the queue, `POST_VERIFYING` (STAT), `COMPLETED`, `FAILED`, and `ERROR` |
| `jobs_failed` | `FAILED` plus `ERROR` |
| `last_error` | Latest error text, secrets scrubbed |
| `prep_phase` | Phase text from the running RAR or PAR2 process (`starting`, `compressing`, `writing`, `Writing recovery`, …). `null` when prep is idle |
| `prep_percent` / `prep_eta_sec` | Prep progress and remaining seconds. `null` when prep is idle |
| `connections_healthy` / `connections_total` | Live NNTP pool versus the configured pool size |

### Health states

`health` in status JSON / watchdog snapshots:

| State | When |
|-------|------|
| `STARTING` | Process boot / before the pool is considered ready |
| `HEALTHY` | All pooled NNTP connections are up (and not disk-paused) |
| `DEGRADED` | Some pool sockets are down; others still work — posting may continue more slowly |
| `RECOVERING` | Pool empty/down, or watchdog declared the bot stuck and kicked reconnect |
| `PAUSED` | Runtime disk full (`ENOSPC` / free space below the 64 MiB reserve on `data/` / `logs/` / `usenet_tmp/`). New POSTs wait; resumes automatically when space returns |
| `STOPPING` | Graceful shutdown in progress (Ctrl+C / SIGTERM) |

Pool-driven updates do not overwrite `PAUSED` or `STOPPING`. An empty `monitor_dir` is **never** an error — idle waiting stays `HEALTHY` when the pool is fine.
### History CSV

`data/pypostx_history.csv` (mode `0600`) gains one row when a job reaches `COMPLETED`.

| Column | Meaning |
|--------|---------|
| `date` | UTC time of the row |
| `source` | Original path under `monitor_dir` |
| `archive_name` | Random on-disk RAR name |
| `password` | RAR password |
| `size` | Source size in bytes |
| `groups` | Newsgroups posted |
| `article_count` | Articles in the NZB |
| `nzb_path` | Written NZB |
| `status` | Job state (`COMPLETED`) |

## systemd

See `systemd/pypostx.service`. Edit `User`, `Group`, `WorkingDirectory`, and the `pypostx` binary path in `ExecStart` / `ExecStop` before install. The unit runs the bot under GNU screen (`-A -d -m -S pypostx`); stop is `screen -S pypostx -X quit`. Attach with `screen -r pypostx` (detach: Ctrl+A D). `Restart=always` and `RestartSec=10` provide OS-level recovery when the screen session exits. The bot must still recover jobs itself from SQLite.

Inside the screen session, Ctrl+C or SIGTERM stops the process completely: RAR/PAR2 children are killed, NNTP sockets are closed, SQLite is flushed if possible. A second Ctrl+C exits immediately. If shutdown still hangs, the process is forced off after 8 seconds.

## Disk pause

Before RAR/PAR2 the bot reads free space on the `usenet_tmp/` filesystem (`shutil.disk_usage`).

Required free bytes:

```text
source_size × disk_space_multiplier  +  min_free_bytes
     (default 2.5)                         (default 2 GiB OS reserve)
```

If free space is below that, the job enters `PREPARATION_PAUSED` and retries every 5 s. User data is never deleted to free space. `min_free_bytes` is headroom for a smooth OS — not “current free disk”.

If the disk fills during upload (status/SQLite/log writes hit `ENOSPC`), the bot sets health `PAUSED`, stops posting new articles, and waits until at least 64 MiB is free again on `data/`, `logs/`, and `usenet_tmp/`. It then resumes automatically. A full disk does not exit the process.

## Single instance

`data/pypostx.lock` is an `fcntl` exclusive lock. A second `./pypostx` exits with a clear error.

## After reboot

1. Load SQLite.
2. `recover_jobs` maps workspace artifacts to the earliest safe state.
3. Reconnect the NNTP pool with exponential backoff + jitter (cap 300 s).
4. Resume pending articles only.

A missing Usenet server for seconds through hours must not exit the process.

## When a job does not finish

| What you see | What to do |
|--------------|------------|
| Release in `usenet_error/` | SFV preflight failed. Nothing was packed or posted. Fix the release or the SFV, then move the folder back into `monitor_dir`. The previous job is `ERROR` (terminal), so the bot starts a new one. |
| Job `FAILED` | Leave `usenet_tmp/` and the source in place. Read `logs/pypostx.log` and `./pypostx --status`. On the next start, recovery resumes that job when the RAR is still in the workspace and articles are unfinished, or when every article succeeded and only the NZB step is left. A failure before any workspace exists stays `FAILED` until you fix the cause and drop the release again. |
| `Orphan workspace quarantined` | An `usenet_tmp/` folder has no matching job. It is marked `QUARANTINED` and the bot does not delete it. Read the log before you remove that folder yourself. |
| `Watchdog: STUCK` | No article progress for `no_progress_sec` while posting (example default `600`), or no worker activity for `worker_heartbeat_sec` (example default `120`). The bot logs the stall, sets health `RECOVERING`, and reconnects the NNTP pool. The job is not aborted. |
| Need the RAR password | After `COMPLETED`: `data/pypostx_history.csv`. Also in SQLite (`data/pypostx.sqlite3`, column `archive_password`) and in the NZB as `<meta type="password">`. Not in the log and not in `--status`. |
