# 8. Intended sources (scene FTP / 0DAY private torrent trackers)

PyPostX is a **Usenet upload bot**. It does **not** download from remote sites by itself. You (or your own tooling) place **complete** releases into `monitor_dir`; the bot then SFV-checks, packs, posts, and writes an NZB.

**Works with:** scene releases via **scene FTP**, and **0DAY private torrent trackers**.

Index: [docs/README.md](README.md) · Pipeline: [02-end-to-end-data-flow.md](02-end-to-end-data-flow.md) · Ops: [03-operations.md](03-operations.md).

---

## What this project is built for

| Source | What you drop into `monitor_dir` |
|--------|----------------------------------|
| **Scene via scene FTP** | Scene release folders (payload + scene `*.sfv`) after you pull them with your own FTP client |
| **0DAY private torrent trackers** | **0DAY scene files** — finished scene release trees (payload + scene `*.sfv`) after download from a 0DAY private tracker |

In both cases PyPostX only sees **local files**. For 0DAY this repository ships a **qBittorrent completion hardlink helper** only (not a torrent client): [`scripts/qbit-hardlink.sh`](../scripts/qbit-hardlink.sh) — full guide: [10-qbittorrent-0day.md](10-qbittorrent-0day.md).

---

## What belongs in `monitor_dir`

| Drop type | Requirement |
|-----------|-------------|
| Scene-style **folder** | Payload files + at least one `*.sfv`; SFV preflight must pass before RAR/PAR2/POST |
| Single **file** | Optional; SFV gate runs only if a sibling `*.sfv` references that file |

Wait until your download/copy has **finished** before the bot’s stability checks treat the tree as ready. Incomplete trees often fail SFV and are moved to `usenet_error/` (bot quarantine — nothing packed or posted).

Do **not** point download staging at `usenet_tmp/` or `data/`.

---

## Operator responsibility

1. Obtain releases (scene FTP with your client, and/or 0DAY private trackers via qBittorrent + optional [`qbit-hardlink.sh`](../scripts/qbit-hardlink.sh)).
2. Ensure each finished release folder (or file) appears under `monitor_dir` from `PyPostX.conf`.
3. Keep `./pypostx` running (or under systemd). The bot handles SFV → RAR → PAR2 → NNTP → NZB.

Credentials for trackers or torrent clients never belong in this repo, the README, or public issues — only in your private tools and local `PyPostX.conf` (NNTP only).

qBittorrent setup: [10-qbittorrent-0day.md](10-qbittorrent-0day.md).

---

## Related

- SFV / job flow: [02-end-to-end-data-flow.md](02-end-to-end-data-flow.md)
- Failures / `usenet_error/`: [03-operations.md](03-operations.md)
- Security: [04-security.md](04-security.md)
