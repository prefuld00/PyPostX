# PyPostX

<p align="center">
  <img src="assets/logo.jpg" alt="PyPostX logo" width="280">
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-1.6.0-green.svg" alt="Version">
  <img src="https://img.shields.io/badge/python-3.11+-blue.svg" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT">
</p>

Production-grade Python 3 Usenet upload bot with an invisible/obfuscated posting workflow.

## What it does

Watches a drop folder, packs each release, posts to Usenet over TLS, then writes an NZB.

**Works with:**

| Source | How |
|--------|-----|
| **Scene via scene FTP** | Drop finished scene release folders (payload + scene `*.sfv`) into `monitor_dir` after you pull them with your own FTP client |
| **0DAY private torrent trackers** | Download **0DAY scene files** (release folder + scene `*.sfv`) with qBittorrent, then hardlink into `monitor_dir` via [`scripts/qbit-hardlink.sh`](scripts/qbit-hardlink.sh) |

PyPostX verifies SFV integrity before anything is uploaded. It does **not** speak FTP or BitTorrent itself — ingest is operator-side (or the shipped qBittorrent completion helper for 0DAY).

- Monitor `monitor_dir` → stability wait → SFV preflight
- Encrypted RAR + PAR2 (sizes in `PyPostX.conf`; security locked in `config.py`)
- Parallel NNTP `POST` with article obfuscation
- Optional `STAT` post-check before NZB / cleanup
- Atomic NZB to `output_dir`; crash recovery via SQLite
- Failed SFV → `usenet_error/` (no RAR/PAR2/upload)

**Inspired by** [ngPost](https://github.com/mbruel/ngPost) — ideas for obfuscation and the RAR → PAR2 → post pipeline; the project logo is also inspired by the ngPost logo. PyPostX is its own implementation, not a compatible clone.

## Screenshots

Live NNTP upload: parallel `Posted article` lines with per-article progress bars (multi-part RAR):

<p align="center">
  <img src="assets/upload-progress.jpg" alt="PyPostX live upload progress — parallel article POSTs with progress bars" width="720">
</p>

## Quick start

On a fresh Linux host (Debian/Ubuntu):

```bash
cd /path/to/PyPostX
chmod +x ./install.sh ./pypostx
./install.sh
cp PyPostX.conf.example PyPostX.conf
chmod 600 PyPostX.conf
# Edit PyPostX.conf: monitor_dir, output_dir, [server], groups, …
# Never commit PyPostX.conf (gitignored). Security/obfuscation is locked in config.py.
./pypostx
```

**Required:** `./pypostx` starts only if a local `PyPostX.conf` exists (create it by copying or renaming `PyPostX.conf.example` → `PyPostX.conf`, then edit). Without that file the process exits immediately. Prefer `cp` so the example template stays in the tree for reference.

`install.sh` installs system packages (`python3`, `rar`, `par2`), creates `.venv`, and runs `pip install -e .`. Runtime has **no** third-party pip packages (stdlib only). Options:


| Command                      | Effect                                            |
| ---------------------------- | ------------------------------------------------- |
| `./install.sh`               | System deps + venv + editable install             |
| `./install.sh --dev`         | Same, plus pytest extras (`requirements-dev.txt`) |
| `./install.sh --system-only` | Only `apt` packages (no venv/pip)                 |


Pip files:


| File                                         | Purpose                                       |
| -------------------------------------------- | --------------------------------------------- |
| [requirements.txt](requirements.txt)         | Runtime — empty (documented; no packages)     |
| [requirements-dev.txt](requirements-dev.txt) | Tests: pytest, pytest-asyncio, pytest-timeout |


You can also skip the installer and run `./pypostx` directly if Python 3.11+, `/usr/bin/rar`, and `/usr/bin/par2` are already installed.

```bash
./pypostx --version
./pypostx --status
./pypostx --fulldebug
```

On start the bot creates any missing runtime directories under `work_dir` (`usenet_tmp/`, `usenet_error/`, `data/`, `logs/`) plus `monitor_dir` and `output_dir` from `PyPostX.conf`. Drop releases into the configured monitor folder; NZBs are written to the configured output folder. SFV-preflight failures go to `usenet_error/` (no RAR/PAR2/upload).

**Privacy:** Never document real home paths, hostnames, usernames, or passwords in the README, docs, changelog examples, or issues. Keep those only in your local `PyPostX.conf` (copy from `PyPostX.conf.example`).

### Host dependencies

- Python 3.11+
- `/usr/bin/rar`
- `/usr/bin/par2` (par2cmdline)
- GNU `screen` (for the shipped systemd unit)

## Intended sources

PyPostX is built for **scene releases via scene FTP** and **0DAY private torrent trackers**. Place complete scene folders (or files) into `monitor_dir`; keep `./pypostx` running. Overview: [docs/08-intended-sources.md](docs/08-intended-sources.md).

**Scene + scene FTP:** download releases with your FTP client, then move finished folders into `monitor_dir`.

**0DAY private tracker + qBittorrent:** download **0DAY scene files**, then on torrent completion run the hardlink helper so the finished scene release appears under `monitor_dir` without copying seed data:

```text
/path/to/PyPostX/scripts/qbit-hardlink.sh "%N" "%L" "%F"
```

Full qBittorrent setup (same filesystem, Options → Downloads, troubleshooting): [docs/10-qbittorrent-0day.md](docs/10-qbittorrent-0day.md).

## Configuration

**Startup gate:** Without a local `PyPostX.conf`, the bot will not start. Copy or rename the public template first:

```bash
cp PyPostX.conf.example PyPostX.conf
chmod 600 PyPostX.conf
# edit PyPostX.conf, then:
./pypostx
./pypostx --conf /path/to/PyPostX.conf
```


| File                                           | Role                                                                            |
| ---------------------------------------------- | ------------------------------------------------------------------------------- |
| [`PyPostX.conf.example`](PyPostX.conf.example) | Public template (placeholders) — not loaded at runtime |
| `PyPostX.conf` | Your local config (gitignored) — **required** to start |
| [`lang/`](lang/) | Setting-help packs: english, german (more via pull request) |
| `src/pypostx/config.py` | **Locked** security profile only (encrypted RAR, obfuscation) — edit flags here |

| Setting | Where |
|---------|--------|
| `monitor_dir` / `output_dir` / `groups` / `threads` | `PyPostX.conf` |
| NNTP host/user/pass/`connection` | `[server]` block with `enabled = true` (ngPost-style; only one enabled) |
| Work dir | Project root (`data/`, `logs/`, `usenet_tmp/`, `usenet_error/`) or `work_dir` in conf |
| `language` | `PyPostX.conf` → pack under `lang/` (`english`, `german`; aliases `en` / `de`). Help texts only; logs stay English |
| RAR encryption + obfuscation | Locked in `config.py` (`compress`, `gen_pass`, `obfuscate`, …) |
| RAR volume size / PAR2 % / article size | `PyPostX.conf` (defaults in example) |
| Post-check / log level / disk gate | `PyPostX.conf` |


Inspired by [ngPost.conf](https://github.com/mbruel/ngPost/blob/master/ngPost.conf) (`key = value`). Restart the bot after edits. Do **not** paste private paths or credentials into public docs.

### Supported languages

Setting-help packs under [`lang/`](lang/) (selected with `language = …` in `PyPostX.conf`). Runtime logs stay English.

| Pack | File | Translator |
|------|------|------------|
| English | [`lang/english.conf`](lang/english.conf) | — (source) |
| German | [`lang/german.conf`](lang/german.conf) | prefuld00 |

To add another language, open a **pull request** with a new `lang/<name>.conf` (same keys as [`lang/english.conf`](lang/english.conf)), optional aliases in `src/pypostx/language.py`, and a row in this table (your name or handle in **Translator**).

## systemd

Edit `systemd/pypostx.service` (`User`, `WorkingDirectory`, `ExecStart` / `ExecStop` paths). The unit starts the bot inside GNU **screen** session `pypostx` (`screen -A -d -m`). Host package `screen` required.

```bash
sudo cp systemd/pypostx.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now pypostx
```

Attach / detach the live console:

```bash
screen -r pypostx    # Ctrl+A D to detach
```

`Restart=always` restarts when the screen session exits. `ExecStop` runs `screen -S pypostx -X quit`. After a reboot, SQLite + workspace recovery continues incomplete jobs.

## Tests

```bash
./install.sh --dev
.venv/bin/python -m pytest -q
```

Or manually:

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
# equivalent: .venv/bin/pip install -r requirements-dev.txt && .venv/bin/pip install -e .
.venv/bin/python -m pytest -q
```

- Unit tests cover randomness, yEnc, article planning, obfuscation, NZB IDs, SQLite retry, RAR/PAR2 argv.
- Integration tests drive a fake NNTP TLS server (auth, POST, retry Message-IDs, reconnect).
- End-to-end tests create an encrypted RAR, 100% PAR2, post, write an NZB, decode yEnc, extract with the password, and compare SHA-256.



## Safety

- Original files and workspaces are deleted only after NZB atomic write + SQLite `COMPLETED` (and, by default, after NNTP `STAT` confirms every Message-ID).
- Orphan workspaces are quarantined, never auto-deleted.
- NNTP and RAR passwords are never logged, never written to `--status`, and are scrubbed from exceptions. The RAR password is stored in SQLite, the history CSV, and the NZB (`<meta type="password">`).
- TLS certificate verification is enabled for production NNTP (port 563). Tests use a local fake server with a dedicated SSL context.



## Docs

Full index and reading order: **[docs/README.md](docs/README.md)**.


| Doc                                                                | For                                                     |
| ------------------------------------------------------------------ | ------------------------------------------------------- |
| [CHANGELOG.md](CHANGELOG.md)                                       | Version history                                         |
| [docs/01-architecture.md](docs/01-architecture.md)                 | Layout, process model, hard invariants                  |
| [docs/02-end-to-end-data-flow.md](docs/02-end-to-end-data-flow.md) | Monitor → prepare → POST → NZB → cleanup                |
| [docs/03-operations.md](docs/03-operations.md)                     | Prerequisites, CLI, systemd, disk pause, health, failures |
| [docs/04-security.md](docs/04-security.md)                         | Locked security profile, obfuscation, provider tracing  |
| [docs/05-module-jobs.md](docs/05-module-jobs.md)                   | Developer appendix: job/article enums, SQLite           |
| [docs/06-rar-par2.md](docs/06-rar-par2.md)                         | `rar_size` vs `par2_pct` vs `article_size`              |
| [docs/07-post-check.md](docs/07-post-check.md)                     | NNTP STAT after POST                                    |
| [docs/08-intended-sources.md](docs/08-intended-sources.md)         | Scene FTP / 0DAY private torrent trackers → `monitor_dir` |
| [docs/09-configuration.md](docs/09-configuration.md)               | Full `PyPostX.conf` reference, language packs           |
| [docs/10-qbittorrent-0day.md](docs/10-qbittorrent-0day.md)         | qBittorrent completion → hardlink into `monitor_dir`    |
| [docs/11-newznab-nzbadd.md](docs/11-newznab-nzbadd.md)             | After Usenet success → NNTmux `nzbadd`                  |
| [docs/12-nntmux-install.md](docs/12-nntmux-install.md)             | Install NNTmux, API token, import so releases show      |




## FAQ

**Does the bot survive a reboot?**  
Yes. Job and article state live in SQLite (`data/`). On start, incomplete jobs resume from the earliest safe step (RAR, PAR2, upload, or NZB). Workspaces under `usenet_tmp/` are kept until `COMPLETED`. See [docs/03-operations.md](docs/03-operations.md).

**Where is the SQLite database?**  
On first start the bot creates `work_dir/data/` (default: next to `./pypostx`) and the file `data/pypostx.sqlite3` (mode `0600`). That database holds jobs, article Message-IDs, and resume state. Same folder: lock file, status JSON, and history CSV. Do not delete `data/` while jobs are unfinished.

**What belongs in** `usenet_upload/` **/** `monitor_dir`**?**  
Releases from **scene FTP** or **0DAY private torrent trackers**: a folder with payload files and at least one `*.sfv`, or a single file. Folder jobs require a valid SFV preflight pass before any packing or posting. See [docs/08-intended-sources.md](docs/08-intended-sources.md).

**Does PyPostX download from scene FTP or BitTorrent?**  
No. For scene FTP use your own client. For 0DAY private trackers use qBittorrent and optionally [`scripts/qbit-hardlink.sh`](scripts/qbit-hardlink.sh) on completion ([docs/10-qbittorrent-0day.md](docs/10-qbittorrent-0day.md)). PyPostX only packs and posts.

**What happens if SFV check fails?**  
No RAR, no PAR2, no NNTP. The whole release is moved to `usenet_error/` and the job ends in `ERROR`. Fix the release (or the SFV), then place it back in the monitor directory if you want to retry. Incomplete downloads are a common cause.

**Do I need an SFV for a single file?**  
Only if a sibling `*.sfv` in the same directory references that file. Otherwise the SFV gate is skipped (non-scene single-file drop).

**When are originals and temp RAR/PAR2 deleted?**  
Only after the NZB is written atomically, the job is `COMPLETED`, and (by default) every Message-ID passed NNTP `STAT`. Until then, workspace and source stay on disk.

**Where is the NZB?**  
`output_dir/<original-source-basename>.nzb` (path from `PyPostX.conf`). The NZB name follows the source folder or file name, not the random RAR archive name.

**Is this ngPost-compatible?**  
No. PyPostX is a separate product. It was **inspired by** [ngPost](https://github.com/mbruel/ngPost) (obfuscation ideas and the RAR → PAR2 → post pipeline) but is not a port or drop-in clone. Settings and behaviour are documented under [docs/](docs/README.md) — especially [04-security.md](docs/04-security.md) and [06-rar-par2.md](docs/06-rar-par2.md).

**How do I change settings (server, groups, PAR2 %)?**  
Edit `PyPostX.conf` and restart the bot. Obfuscation/encryption flags cannot be turned off (locked in `config.py`). Invalid values fail at startup.

**Can SABnzbd repair damaged RAR with the PAR2 files?**  
Yes. PAR2 is generated over the finished RAR set (`par2_pct` in conf; example default `100`). SABnzbd uses that parity to reconstruct missing or damaged RAR bytes before extract. See [docs/06-rar-par2.md](docs/06-rar-par2.md).

**What does the STAT post-check do?**  
After every article reports `POST` 240, PyPostX asks the server `STAT <Message-ID>`. Missing articles are reposted with a new Message-ID before NZB/cleanup. Presence only — not a body CRC check. See [docs/07-post-check.md](docs/07-post-check.md).

**Are passwords logged?**  
No. NNTP and RAR passwords are scrubbed from logs and exceptions and never written to `--status`. The RAR password is stored in SQLite and the history CSV (both mode `0600`) and inside the NZB as `<meta type="password">`. Protect `data/` and `output_dir`.

**Does obfuscation hide my posting account from the Usenet provider?**  
No. `OBFUSCATE` / `GEN_NAME` randomize Subject, From, yEnc `name=`, and the on-disk RAR name so the **release title is not visible in those fields**. They do **not** stop the posting server from adding `Injection-Info` (and related headers such as legacy `X-Trace`) or from tying Message-IDs to your NNTP login. That tracing is done by the **injecting provider**, not by PyPostX, and cannot be turned off in the client. Dutch courts have previously ordered providers such as **Eweka** to disclose subscriber data linked to uploads (see citations in [docs/04-security.md](docs/04-security.md)). Operators who care about that disclosure path typically use a **crypto-payable** Usenet account and post only over a **VPN**; PyPostX does not provide either.

**Can investigators learn the filename from Usenet article headers alone?**  
With defaults, article Subject / yEnc `name=` are random and are not derived from the release name, so those fields do not reverse to the original basename. The **NZB file name** still uses the original release basename; anyone who has the NZB knows the title. Provider injection headers and account logs are a separate channel (see previous FAQ).

**Can I run two instances?**  
No. `data/pypostx.lock` is exclusive. A second `./pypostx` exits with a clear error.

**Do I need pip packages to run?**  
No runtime pip dependencies (stdlib only). You still need host binaries `rar` and `par2`. Use `./install.sh` on a fresh system, or `./install.sh --dev` for tests.

**Why did SABnzbd fail SFV with “No such file” after download?**  
Often download-side rename (e.g. SABnzbd `deobfuscate_final_filenames`), not a bad upload. Scene music with track-style SFV names is especially sensitive; scene video usually is not. CRC of the media may still match.

## Contributing

Issues and pull requests are welcome. Please include tests for behavior changes and never paste live paths, NNTP credentials, or RAR passwords into tickets. New language packs: open a pull request (see [Supported languages](#supported-languages)). See [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/SECURITY.md](docs/SECURITY.md).

## License

This project is licensed under the [MIT License](LICENSE).