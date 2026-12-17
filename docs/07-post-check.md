# 7. NNTP STAT post-check

**Canonical** page for presence verification after upload.  
Pipeline context: [02-end-to-end-data-flow.md](02-end-to-end-data-flow.md).

After every article reports NNTP `POST` **240**, PyPostX can confirm that each Message-ID exists on the posting server **before** writing the NZB or deleting the workspace and original source.

This is a **presence** check, not a body CRC/SHA check. It mirrors the practical part of [Nyuu](https://github.com/animetosho/Nyuu)’s post-check: `STAT <Message-ID>` → present or missing → repost missing segments with a **new** Message-ID.

## How to configure

On the enabled `[server]` block in `PyPostX.conf`:

```text
nzbCheck = true    # maps to Settings.post_check
```

Optional tuning (same conf file; defaults match the example / settings defaults):

| Setting | Default | Meaning |
|---------|---------|---------|
| `post_check` | from `nzbCheck` (else settings default `True`) | Master enable |
| `post_check_rounds` | `3` | Max verify → repost → re-verify cycles |
| `post_check_delay_sec` | `0` | Optional sleep before each STAT round |
| `post_check_stat_retries` | `3` | Per-article STAT retries on connection errors |

Set `nzbCheck = false` (or `post_check = false`) for “POST 240 is enough”.

## Flow

```text
Upload done (all SUCCESS + Message-ID)
        │
        ▼
  POST_VERIFYING
        │
        ├─ STAT each id ──223──► keep
        │                 430──► PENDING, clear id, rebuild+POST (new Message-ID)
        │
        ▼
  all 223 ──► GENERATING_NZB → COMPLETED → cleanup
  rounds exhausted / STAT errors ──► FAILED (workspace + original kept)
```

1. Upload completes: every article is `SUCCESS` with a Message-ID.
2. State → `POST_VERIFYING`.
3. For each SUCCESS id, `STAT` on the NNTP pool:
   - **223** — present
   - **430** — missing → mark `PENDING`, clear Message-ID, queue repost
4. Missing articles are rebuilt (`build_article` allocates a **new** Message-ID) and posted again.
5. Repeat until all return 223, or rounds / STAT errors are exhausted → `FAILED`.
6. Only then: NZB from the **final** Message-IDs → `COMPLETED` → delete workspace / original (`rm_posted`).

Crash recovery: `POST_VERIFYING` resumes the STAT/repost gate when the workspace payload is still intact.

## Guarantees

| Guarantees | Does **not** guarantee |
|------------|------------------------|
| Articles with POST 240 are queryable by Message-ID on **that** server before cleanup | Byte-identical body after download |
| Missing segments are reposted before NZB/cleanup | Protection against SABnzbd rename/deobfuscate |
| NZB Message-IDs match IDs that passed STAT | Cross-server propagation delay on other peers |

## Code map

| Module | Role |
|--------|------|
| `nntp.py` | `NntpConnection.stat_article` |
| `post_check.py` | Parallel STAT, mark missing, `verify_and_repair` |
| `scheduler.py` | `_post_check_then_finalize` before NZB/cleanup |
| `jobs.py` | `JobState.POST_VERIFYING` |
| `conf_loader.py` | `[server] nzbCheck` → `post_check` |
