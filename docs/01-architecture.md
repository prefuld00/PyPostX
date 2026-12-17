# 1. Architecture

PyPostX is a single Linux process intended to run under systemd for 24/7 operation.

See also: [docs index](README.md) · [operations](03-operations.md) · [configuration](09-configuration.md) · [security](04-security.md)

## Layout

```text
pypostx                     CLI launcher
src/pypostx/                library
scripts/qbit-hardlink.sh    qBittorrent completion → hardlink into monitor_dir
tests/                      unit / integration / e2e
systemd/pypostx.service
PyPostX.conf.example        public operator template
PyPostX.conf                local operator config (gitignored; required to start)
src/pypostx/config.py       locked security / obfuscation profile
<monitor_dir>/              upload drop folder (from conf)
<output_dir>/               NZB output (from conf)
work_dir/usenet_error/      SFV-preflight quarantine (bot)
work_dir/usenet_tmp/        per-job workspaces
work_dir/data/              sqlite, lock, status, history
work_dir/logs/              rotating pypostx.log
```

`work_dir` defaults to the project root (directory that contains `./pypostx`).

Intended drops: [08-intended-sources.md](08-intended-sources.md) · qBittorrent 0DAY: [10-qbittorrent-0day.md](10-qbittorrent-0day.md).

## Process model

| Component | Role |
|-----------|------|
| `DirectoryMonitor` | Polls `monitor_dir` (`monitor_sec_delay_scan`); stability on size/mtime (files) or tree fingerprint (folders) |
| `BotEngine` | Job queue, prep (RAR/PAR2), upload, NZB, cleanup |
| `ConnectionPool` | TLS NNTP pool sized by `[server] connection` in conf |
| `ArticleUploader` | `threads` posting workers, bounded article queue |
| `Watchdog` | Idle vs stuck; empty monitor is never an error |
| `Database` | SQLite WAL, transactional job/article state |

Prep concurrency is **one** RAR/PAR2 pipeline (`prepare_concurrency`). Upload of job A can overlap discovery of job B; two PAR2 processes are not started at once.

Pool and worker sizes come from **`PyPostX.conf`** (example defaults: `connection = 40`, `threads = 8`) — not from hard-coded constants in the docs.

## Hard invariants

1. **Data integrity wins.** Originals are deleted only after NZB fsync+rename and SQLite `COMPLETED`.
2. **Recovery wins over cleanup.** Unknown `usenet_tmp/` folders are quarantined, never deleted automatically.
3. **Stability wins over parallelism.** One POST per pooled connection at a time.
4. **NZB is the index.** It contains only Message-IDs that received NNTP `240` and, when post-check is on (`nzbCheck` / `post_check`), also `STAT` **223**. See [07-post-check.md](07-post-check.md).

## Layers (pointers only)

Encryption, random archive names, and Usenet header/yEnc obfuscation are documented in **[04-security.md](04-security.md)**.  
RAR volume size vs PAR2 vs article byte size: **[06-rar-par2.md](06-rar-par2.md)**.
