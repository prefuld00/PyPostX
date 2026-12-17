# 5. Module: `jobs.py` (developer appendix)

**Audience:** contributors reading `src/pypostx/jobs.py`.  
**Operators:** you can skip this page — use [02-end-to-end-data-flow.md](02-end-to-end-data-flow.md) and [03-operations.md](03-operations.md).

Domain models and enums only — **no I/O**. SQLite and orchestration live elsewhere.

## `JobState` (summary)

| Phase | States |
|-------|--------|
| Queue | `QUEUED` (production insert); early `DISCOVERED` / `WAITING_STABILITY` reserved |
| SFV | `SFV_PREFLIGHT` → `SFV_VALID` / `SFV_FAILED` → `MOVING_TO_ERROR` → `ERROR` |
| RAR | `RAR_CREATING` → `RAR_CREATED` → `RAR_VALIDATING` → `RAR_VALID` |
| PAR2 | `PAR2_*` (skipped when `par2_pct = 0` or `gen_par2` false) |
| Ready | `PREPARATION_COMPLETE` |
| Upload | `POSTING`, `POST_PARTIAL` |
| Verify | `POST_VERIFYING` — [07-post-check.md](07-post-check.md) |
| Finish | `GENERATING_NZB` → `COMPLETED` |
| Fail / special | `FAILED`, `PREPARATION_PAUSED`, `ORPHANED`, `QUARANTINED` |
| Legacy | `PREPARING`, `ARCHIVED`, `PAR2`, `READY_TO_POST` — still recovered from old DB rows |

**Terminal:** `COMPLETED`, `FAILED`, `QUARANTINED`, `ERROR` — not resumed as active work.  
**Recoverable:** all other in-progress states (`recover_jobs` after crash).

## `ArticleStatus`

`PENDING` → `POSTING` → `SUCCESS` (`240`, plus `STAT` 223 when post-check on) or `FAILED` (may retry).  
NZB uses only `SUCCESS` rows with a non-empty final `message_id`.

## `HealthState`

`STARTING`, `HEALTHY`, `DEGRADED`, `RECOVERING`, `PAUSED`, `STOPPING`.  
Operator-facing meanings: [03-operations.md](03-operations.md#health-states).

## Dataclasses

- **`ArticlePlan`** — one Usenet article (byte range of one workspace file): indices, offset/size, attempts, `message_id`, status.
- **`Job`** — persistent record: `archive_name`, `archive_password`, workspace, counters, `nzb_path`, `poster_from`, `groups`, `files`.

## SQLite schema (summary)

Canonical DDL lives in `src/pypostx/database.py` (`SCHEMA`). WAL mode, foreign keys on, file mode locked to `0600`.

| Table | Role |
|-------|------|
| `jobs` | One row per job: source path/size/mtime/hash, `archive_name`, **`archive_password`**, workspace, `state`, article counters, `nzb_path`, `error`, `poster_from`, `groups`, `files_json` |
| `articles` | Plan + progress per segment: file name/part, byte range, `attempt`, `message_id`, `status`, `bytes_posted`, `last_error` |
| `orphans` | Quarantine notes for unknown `usenet_tmp/` paths |
| `meta` | Key/value store for bot metadata |

Partial unique index on `jobs(source_path)` while state is **not** `COMPLETED` / `FAILED` / `QUARANTINED` — prevents two active jobs for the same source. On SFV failure the bot moves the release to `usenet_error/` and **updates** `source_path` to that new location before state `ERROR`, so the original `monitor_dir` path is free for a corrected re-drop.

Passwords in `jobs.archive_password` are never written to logs or `--status`. Treat `data/pypostx.sqlite3` as secret.