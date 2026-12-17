# PyPostX documentation

English technical docs for operators and contributors.  
Day-to-day settings live in **`PyPostX.conf`** (from `PyPostX.conf.example`).  
Security / obfuscation flags live only in **`src/pypostx/config.py`**.

## Contents

Install and FAQ: [README.md](../README.md).  
Contributing: [CONTRIBUTING.md](../CONTRIBUTING.md) · Security policy / review: [SECURITY.md](SECURITY.md).

Then read in this order.

| # | Doc | Why |
|--:|-----|-----|
| 1 | [01-architecture.md](01-architecture.md) | Process layout & hard invariants |
| 2 | [02-end-to-end-data-flow.md](02-end-to-end-data-flow.md) | Monitor → prepare → POST → NZB → cleanup |
| 3 | [03-operations.md](03-operations.md) | Prerequisites, CLI, systemd, disk pause, recovery, health, failures |
| 4 | [04-security.md](04-security.md) | Locked security profile, obfuscation, provider `Injection-Info` limits |
| 5 | [05-module-jobs.md](05-module-jobs.md) | Developer appendix: job/article enums, SQLite summary |
| 6 | [06-rar-par2.md](06-rar-par2.md) | RAR volumes vs PAR2 vs Usenet articles |
| 7 | [07-post-check.md](07-post-check.md) | NNTP `STAT` after `POST` |
| 8 | [08-intended-sources.md](08-intended-sources.md) | Scene-style / 0DAY BitTorrent → `monitor_dir` |
| 9 | [09-configuration.md](09-configuration.md) | Full `PyPostX.conf` reference, `[server]` rules, language packs |
| 10 | [10-qbittorrent-0day.md](10-qbittorrent-0day.md) | qBittorrent completion → hardlink into `monitor_dir` |
| 11 | [11-newznab-nzbadd.md](11-newznab-nzbadd.md) | NNTmux / newznab-tmux `nzbadd` after Usenet success |
| 12 | [12-nntmux-install.md](12-nntmux-install.md) | Install NNTmux, enable API token / `can_post`, import cron |
| 13 | [13-security-audit.md](13-security-audit.md) | Hardening audit 1.6.0 — findings, adversarial re-attacks, residual risks |
| — | [SECURITY.md](SECURITY.md) | Vulnerability reporting, posture, security-test inventory |

## Single source of truth

| Concern | Canonical doc | Do not re-explain elsewhere |
|---------|---------------|------------------------------|
| Operator runtime | [03-operations.md](03-operations.md) | — |
| Every conf key / aliases / locked keys | [09-configuration.md](09-configuration.md) | Short cross-links only |
| Encryption, random names, Usenet obfuscation | [04-security.md](04-security.md) | Short cross-links only |
| `rar_size` / `par2_pct` / `article_size` | [06-rar-par2.md](06-rar-par2.md) | — |
| STAT post-check | [07-post-check.md](07-post-check.md) | — |
| qBittorrent / 0DAY hardlink | [10-qbittorrent-0day.md](10-qbittorrent-0day.md) | — |
| NNTmux install + API token | [12-nntmux-install.md](12-nntmux-install.md) | Short nzbadd notes stay in 11 |
## Config at a glance

| File | Loaded at runtime? | Contents |
|------|--------------------|----------|
| [`PyPostX.conf.example`](../PyPostX.conf.example) | No | Public template (placeholders) |
| `PyPostX.conf` | **Yes — required** | Paths, `[server]`, sizes, threads, `language`, logging |
| [`lang/`](../lang/) | No (help packs) | `english`, `german` (`language = …`); more via pull request |
| [`src/pypostx/config.py`](../src/pypostx/config.py) | Yes (locked) | `COMPRESS`, `GEN_PASS`, `OBFUSCATE`, … |

Defaults quoted in these docs match `PyPostX.conf.example` and `config.py` unless noted. Prefer the conf keys (`connection`, `threads`, `par2_pct`) over hard-coded numbers in prose.
