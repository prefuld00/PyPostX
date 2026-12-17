# 2. End-to-end data flow

Canonical step-by-step from drop folder to NZB.  
Security details → [04-security.md](04-security.md). RAR/PAR2 sizes → [06-rar-par2.md](06-rar-par2.md). STAT gate → [07-post-check.md](07-post-check.md).

## Pipeline at a glance

```text
monitor_dir/<file-or-folder>          ← PyPostX.conf
        │
        ▼
   DirectoryMonitor (stability)
        │
        ▼
   Job QUEUED in SQLite — one job per top-level entry
        │
        ▼
   One prepare+upload at a time (next entry waits)
        │
        ▼
   Workspace usenet_tmp/<archive_name>/
        │
        ├─► encrypted RAR   (rar_size; layout/password → config.py)
        ├─► PAR2            (par2_pct / gen_par2)
        │
        ▼
   Article plan (article_size byte chunks)
        │
        ▼
   threads workers + connection-sized NNTP TLS pool
   (obfuscated headers + yEnc — see security doc)
        │
        ▼
   STAT post-check (nzbCheck / post_check)
        │
        ▼
   Atomic NZB → output_dir/<original-name>.nzb
        │
        ▼
   COMPLETED → delete workspace → delete original (rm_posted)
```

## Step-by-step

### 1. Discovery

`DirectoryMonitor` polls `monitor_dir` from `PyPostX.conf`.

- Top-level **files** and **folders** (no symlinks, no `.*` names). Nested folders belong to the parent job.
- First sight logs `NEW incoming file …` or `NEW incoming folder …`.
- A **file** is stable after `stability_checks` consecutive scans with unchanged size/mtime.
- A **folder** is stable when the full tree fingerprint (paths + sizes + mtimes) is unchanged and at least one file exists.
- One NZB per top-level entry (`<name>.nzb`).

### 2. Job creation

If no **active** job exists for that source path:

1. Allocate `job_id` (UUID). Archive name / password follow the locked security profile ([04-security.md](04-security.md)).
2. Partial SHA-256 hint of the source.
3. Insert `QUEUED`, enqueue on the bounded job queue.

Duplicate protection: partial unique index on `source_path` while state is not terminal.

### 3. Preparation (disk-gated)

Scheduler runs **one job at a time**.

1. Free-space gate: `source_size × disk_space_multiplier + min_free_bytes` (see [03-operations.md](03-operations.md)). Insufficient → `PREPARATION_PAUSED`.
2. If `sfv_preflight_check` (default on): SFV integrity gate. Folder jobs need ≥1 `*.sfv`. Failure → move to `usenet_error/`, state `ERROR`, **no** RAR/PAR2/POST. Single files without a sibling SFV skip the check.
3. Create `usenet_tmp/<archive_name>/` (`0700`).
4. Build payload: encrypted RAR when `COMPRESS` is on (locked in `config.py`). Mechanics and `rar_size` / `par2_pct`: [06-rar-par2.md](06-rar-par2.md).

### 4. Article planning

1. `list_upload_files` — payload first, then main `.par2`, then `.vol*.par2`.
2. `plan_job_articles` splits each file into `article_size` ranges (conf; example default `716800`).
3. Persist plan as `PENDING` → state `PREPARATION_COMPLETE`.

### 5. Upload

`ArticleUploader.upload_job`:

1. Load non-`SUCCESS` articles (resume-friendly).
2. Start `threads` workers (conf).
3. Each article: read → `build_article` (new Message-ID; obfuscation per [04-security.md](04-security.md)) → `POST` → `SUCCESS` or retry up to `retry` times with a **new** Message-ID each attempt.
4. Extra rounds up to `upload_rounds` after backoff.

### 6. STAT post-check

Before NZB or cleanup: [07-post-check.md](07-post-check.md). Controlled by enabled `[server] nzbCheck` (maps to `post_check`) and related conf keys.

### 7. NZB finalize

1. State `GENERATING_NZB`.
2. NZB 1.1 from final Message-IDs. The head includes `<meta type="password">` (the same RAR password stored in SQLite and, at `COMPLETED`, in the history CSV).
3. Atomic write to `output_dir` using the **original source basename**.
4. `COMPLETED` + history CSV row (`0600`).
5. Optional: POST NZB (+ NFO) to NNTmux / newznab-tmux when `[newznab] enabled = true` — [11-newznab-nzbadd.md](11-newznab-nzbadd.md). Failures are logged; COMPLETED is kept.
6. Delete workspace; if `rm_posted`, delete original under `monitor_dir`.

#### NZB structure (what downloaders see)

PyPostX writes NZB **1.1** XML (`build_nzb_xml` in `nzb.py`), mode `0600`:

| Piece | Content |
|-------|---------|
| File name on disk | `<original-source-basename>.nzb` (not the random RAR name) |
| `<head><meta type="password">` | RAR `-hp` password (when a password was generated / set) |
| `<file poster=… subject=…>` | One `<file>` per workspace payload / PAR2 file |
| File order | `.rar` volumes first, then main `.par2`, then `.vol*.par2` |
| NZB `subject` | `[i/n] - "filename" yEnc (1/parts)` using the **on-disk workspace names** (random archive name when `GEN_NAME` is on) |
| `<groups>` | Every group from conf (same list on each file) |
| `<segment number=… bytes=…>` | Final Message-ID that received POST `240` (and STAT `223` when post-check is on) |

NNTP wire headers (Subject / From / yEnc `name=`) are still obfuscated per article when `OBFUSCATE` is on — see [04-security.md](04-security.md). The NZB is the index that ties those Message-IDs back into downloadable files; protect `output_dir` like any other secret store.

## Resume after crash

| Artifacts present | Typical resume |
|-------------------|----------------|
| No workspace | `QUEUED` (re-prepare) |
| Payload only | continue after RAR valid (PAR2 unless skipped) |
| Payload + PAR2 | finalize / upload |
| Leftover articles | resume upload; skip already-`SUCCESS` |

## Outputs

| Artifact | Location | When |
|----------|----------|------|
| RAR + PAR2 workspace | `work_dir/usenet_tmp/<name>/` | Prep (deleted after COMPLETED) |
| SQLite | `work_dir/data/pypostx.sqlite3` | Continuously |
| Status JSON | `work_dir/data/pypostx.status.json` | Job boundaries / upload |
| History CSV | `work_dir/data/pypostx_history.csv` | COMPLETED (includes password) |
| SFV failures | `work_dir/usenet_error/` | Preflight fail |
| NZB | `output_dir/<source-basename>.nzb` | Full success; RAR password in `<meta type="password">` |
| Logs | `work_dir/logs/pypostx.log` | Rotating; default `INFO` |

Feeding `monitor_dir` (scene-style / 0DAY BitTorrent): [08-intended-sources.md](08-intended-sources.md).
