# 10. qBittorrent for 0DAY BitTorrent trackers

English setup guide: feed **complete** 0DAY / scene-style torrent releases into PyPostX `monitor_dir` via **hardlinks**, without copying data or breaking the seed.

Companion script: [`scripts/qbit-hardlink.sh`](../scripts/qbit-hardlink.sh).  
Intended sources overview: [08-intended-sources.md](08-intended-sources.md).  
Bot ops: [03-operations.md](03-operations.md).

PyPostX does **not** speak BitTorrent. qBittorrent downloads and seeds; on completion the script hardlinks the finished tree into the bot’s drop folder.

---

## What you get

```text
0DAY / scene torrent (tracker)
        │
        ▼
  qBittorrent  (download + seed — source untouched)
        │
        │  on completion → scripts/qbit-hardlink.sh "%N" "%L" "%F"
        ▼
  BASE_TARGET_DIR/<torrent_name>/…   ← hardlinks (same filesystem)
        │
        │  (= PyPostX monitor_dir, or a subfolder of it)
        ▼
  ./pypostx  → SFV → RAR → PAR2 → NNTP → NZB
```

| Property | Detail |
|----------|--------|
| Link type | **Hardlinks only** (`ln`) — no copy, no move of seed data |
| Seeding | Source files under qBittorrent’s download path stay intact |
| Layout | `BASE_TARGET_DIR/<sanitized_%N>/` mirrors the full torrent tree (any depth) |
| Category `%L` | Accepted for qBittorrent compatibility, **ignored** for the path |

---

## Prerequisites

| Requirement | Why |
|-------------|-----|
| Linux host | Script uses GNU `find` / `stat -c` / `flock` / `realpath` |
| [qBittorrent](https://www.qbittorrent.org/) | Downloads from your 0DAY BitTorrent tracker |
| Same filesystem | Download path and `BASE_TARGET_DIR` **must** share one mount — hardlinks cannot cross devices (`EXDEV`) |
| Writable log/lock dirs | Defaults: `/var/log/qbit-hardlink.log`, `/var/lock/qbit-hardlink.lock` (or change them in the script) |
| PyPostX running | `monitor_dir` points at `BASE_TARGET_DIR` (or a parent that contains those release folders) |

Never commit live tracker URLs, passkeys, or personal absolute paths into this repo.

---

## 1. Install the script

```bash
cd /path/to/PyPostX
chmod +x scripts/qbit-hardlink.sh
```

Edit these variables at the top of `scripts/qbit-hardlink.sh`:

| Variable | Purpose | Example placeholder |
|----------|---------|---------------------|
| `BASE_TARGET_DIR` | Where hardlinked releases appear | `/path/usenet_upload` (= your `monitor_dir`) |
| `LOG_FILE` | Completion log | `/var/log/qbit-hardlink.log` |
| `LOCK_FILE` | Serialize concurrent hardlink work | `/var/lock/qbit-hardlink.lock` |
| `CONTENT_WAIT_SECS` | Wait for incomplete→complete move (default `120`) | env override allowed |

Replace the placeholder with your real directory. Ensure the **qBittorrent process user** can write `BASE_TARGET_DIR`, the log, and the lock file. `BASE_TARGET_DIR` and the qBittorrent download path must be on the **same filesystem** (hardlinks).

Security details for this helper: [SECURITY.md](SECURITY.md).

```bash
# optional sanity check
./scripts/qbit-hardlink.sh --help
```

---

## 2. qBittorrent download layout

1. Open **Options → Downloads**.
2. Set a default save path on the disk/mount you will also use for `BASE_TARGET_DIR`.
3. Optional but recommended: enable **Keep incomplete torrents in:** a sibling incomplete folder on the **same** mount, then move to the complete path when finished. The script waits up to `CONTENT_WAIT_SECS` for files to appear under `%F`.

**Critical:** if qBittorrent saves to `/data/torrents` and `BASE_TARGET_DIR` is on another disk (e.g. `/mnt/usenet`), hardlinks fail with `EXDEV`. Put both on one filesystem (or bind-mount them together).

---

## 3. Run external program on torrent completion

1. Open **Options → Downloads** (or **Tools → Options → Downloads**, depending on UI).
2. Enable **Run external program on torrent completion**.
3. Set the command to (placeholders only — use your real install path locally):

```text
/path/to/PyPostX/scripts/qbit-hardlink.sh "%N" "%L" "%F"
```

| Token | Meaning | Used by script? |
|-------|---------|-----------------|
| `%N` | Torrent name | Yes → sanitized folder name under `BASE_TARGET_DIR` |
| `%L` | Category | Ignored (kept so argument order stays stable) |
| `%F` | Content path (file or folder) | Yes → hardlink **source** |

Quotes around each token are required so spaces in names work.

Older qBittorrent builds sometimes drop an empty `%L`; the script detects a shifted `%F` and still proceeds.

---

## 4. Tracker / category tips (0DAY)

qBittorrent categories and tracker labels are **your** organization tools. This script does **not** create `BASE_TARGET_DIR/<category>/…` — everything lands in `BASE_TARGET_DIR/<torrent_name>/`.

Typical operator patterns:

| Approach | How |
|----------|-----|
| One monitor folder | Set `BASE_TARGET_DIR` = PyPostX `monitor_dir` |
| Category subfolders | Point `BASE_TARGET_DIR` at e.g. `/path/usenet_upload/movies` and use a matching qBittorrent category save path for those torrents; run one script copy (or one `BASE_TARGET_DIR`) per category if you need separate trees |
| SFV / scene layout | Prefer torrents that already include scene `*.sfv` so PyPostX preflight passes |

PyPostX still runs its own SFV gate after the hardlink appears. Incomplete or corrupt trees go to `usenet_error/` — they are not packed or posted.

---

## 5. Wire to PyPostX

In local `PyPostX.conf` (never commit live values):

```text
monitor_dir = /path/usenet_upload
```

That path must be the same as `BASE_TARGET_DIR` (or a parent that contains the hardlinked release folders as **top-level** entries). PyPostX creates **one job per top-level** file or folder under `monitor_dir`.

Keep `./pypostx` (or systemd) running. After a torrent completes:

1. Script hardlinks into `monitor_dir/<name>/`.
2. Monitor stability wait → SFV → RAR → PAR2 → NNTP → NZB.

Hardlinks mean deleting the release under `monitor_dir` after `rm_posted` only removes the **extra directory entries**; the seed files remain as long as qBittorrent still holds links. If both the seed path and the monitor path are unlinked, disk space is freed.

---

## 6. Verify

```bash
# After a test torrent completes:
tail -f /var/log/qbit-hardlink.log

# Confirm same inode (hardlink), not a copy:
stat -c '%i %n' /path/to/qbittorrent/download/Release/file.mkv
stat -c '%i %n' /path/usenet_upload/Release/file.mkv
# → same inode number on success
```

In PyPostX logs you should see `NEW incoming folder …` for the hardlinked release.

---

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `EXDEV` / different devices | Put download path and `BASE_TARGET_DIR` on the same mount |
| Destination exists with different inode | Prior file under the same name is not overwritten; remove or rename the dest, then retry |
| `Content path does not exist` / 0 files | Raise `CONTENT_WAIT_SECS`; check incomplete→complete move; confirm command uses `"%F"` |
| Permission denied on log/lock/target | Fix ownership for the qBittorrent user; `chmod`/`chown` dirs |
| Nothing appears in `monitor_dir` | Confirm completion program is enabled; check log; run script manually with three test args |
| SFV → `usenet_error/` | Incomplete hardlink or bad SFV — fix torrent/content, then drop again |
| Category in path expected | Not supported by this script — use separate `BASE_TARGET_DIR` values or rename after hardlink |

---

## Security / privacy

- Hardlinks do not encrypt data; Usenet packing/encryption is PyPostX’s job ([04-security.md](04-security.md)).
- Do not paste tracker passkeys, qBittorrent WebUI passwords, or real home paths into GitHub docs or issues.
- The completion hook runs as the qBittorrent user — treat the script path and `BASE_TARGET_DIR` as trusted.

---

## Related

- Intended sources: [08-intended-sources.md](08-intended-sources.md)
- Pipeline: [02-end-to-end-data-flow.md](02-end-to-end-data-flow.md)
- Configuration: [09-configuration.md](09-configuration.md)
