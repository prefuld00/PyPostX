# 6. RAR and PAR2 mechanics

**Canonical** page for volume size, PAR2 redundancy, and Usenet article byte size.  
Encryption / random names / folder layout flags → [04-security.md](04-security.md).

PyPostX prep is: **RAR → PAR2 → article plan → upload**. There is no GUI.

## Three independent knobs (operator conf)

Defaults match [`PyPostX.conf.example`](../PyPostX.conf.example):

| Conf key | Example default | Meaning | Is **not** |
|----------|-----------------|---------|------------|
| `rar_size` | `500` (MiB) | RAR **volume** split (`rar a -vNm`). `0` = one complete `.rar` | PAR2 redundancy; Usenet article size |
| `par2_pct` | `100` | PAR2 **recovery %** over the finished RAR set. `0` = skip (or `gen_par2 = false`) | A second copy of the original |
| `article_size` | `716800` (bytes) | Raw payload per **NNTP article** when slicing each finished file | RAR `.partN.rar` volumes |

Also related: `rar_path`, `par2_path`, `par2_memory_mb`, `gen_par2`.

```text
Original release
      │
      ▼
     RAR     ← rar_size only (0 = one archive; N = -vNm volumes)
      │        password / layout ← locked config.py (see 04)
      │  validated with `rar t`
      ▼
    PAR2     ← par2_pct only (0 = skip)
      │
      ▼
  RAR + PAR2 files  →  NNTP articles (article_size chunks)
```

PAR2 is Reed–Solomon recovery so a downloader (e.g. SABnzbd) can reconstruct missing or damaged **RAR** bytes. It does **not** encrypt.

## RAR volumes vs Usenet articles

A few `.part*.rar` files can become **thousands** of NNTP articles. That does **not** mean RAR was split into thousands of volumes.

- Volume names come from the configured `rar` binary.
- Article plans come from `plan_job_articles` reading each finished file in `article_size` chunks.

## Data flow in code

1. `create_encrypted_rar` (`rar.py`) — `asyncio.create_subprocess_exec` via `processes.run_process`.
2. Validate: every volume exists, readable, size > 0, then `rar t`.
3. RAR files are **not** modified after this point.
4. `generate_par2` (`par2.py`) — PAR2 over all payload files (RAR volumes, or the copied original if `COMPRESS` is off). Skipped when `par2_pct == 0` or `gen_par2` is false.
5. Validate: main `{name}.par2` present, `par2 v` against the same payload.
6. Upload order: payload first, then main `.par2`, then `.vol*.par2`.

If RAR fails, PAR2 never starts. If PAR2 fails, the job is `FAILED` (not treated as prepared).

## Folder layout & SFV safety

Locked `RAR_NO_ROOT_FOLDER` / `RAR_EXTRA_OPTIONS` (see [04-security.md](04-security.md)):

- Directory sources are passed with a trailing `/` so members are relative to the folder (not `ReleaseName/…`).
- After packing, members are listed across **all** volumes (`rar vb` on part1 alone is incomplete for RAR 5+).
- Every basename from source `*.sfv` must exist as a flat member — otherwise the job fails closed (protects `cksfv -g` after download).

## Binaries

| Tool | Conf | Notes |
|------|------|-------|
| RAR | `rar_path` (example `/usr/bin/rar`) | Probed at startup when compression is on; `a` + locked extras + `-hp` when a password is set + `-vNm` when `rar_size > 0` |
| PAR2 | `par2_path` (example `/usr/bin/par2`) | par2cmdline; if the basename contains `parpar`, argv switches to ParPar (`-o` / `-r N%`). Memory cap: `par2_memory_mb` |

## Async subprocesses

Long RAR/PAR2 work uses `asyncio.create_subprocess_exec` so progress can be read without blocking the monitor, watchdog, or NNTP pool. Live 0–100% bars are terminal-only (`prep_percent` / `prep_eta_sec` also appear in `--status`).
