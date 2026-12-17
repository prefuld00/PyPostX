# 11. NNTmux / newznab-tmux NZB add (after Usenet post)

After a job reaches **COMPLETED** and the NZB is written to `output_dir`, PyPostX can optionally **POST** that NZB (and a scene `*.nfo` when present) to an [NNTmux / newznab-tmux](https://github.com/NNTmux/newznab-tmux) indexer via **API v2** `POST /api/v2/nzbadd`.

Index: [docs/README.md](README.md) · Pipeline: [02-end-to-end-data-flow.md](02-end-to-end-data-flow.md) · Conf reference: [09-configuration.md](09-configuration.md) · Indexer install: [12-nntmux-install.md](12-nntmux-install.md).

This is **staging on the indexer**, not confirmation that the release is already searchable. The indexer operator still runs the usual import artisans (`nntmux:import-nzbs` / `nntmux:import-nfos`) against the configured upload folder.

---

## Flow

```text
Usenet POST (+ optional STAT) OK
        │
        ▼
  Atomic NZB → output_dir/<release>.nzb
  SQLite COMPLETED
        │
        ▼
  [newznab] enabled = true ?
        │
       yes → POST multipart /api/v2/nzbadd
        │         nzb=@….nzb
        │         nfo=@….nfo   (optional)
        │         api_token + apikey
        │         cat=…
        │
        ▼
  Cleanup workspace / rm_posted (unchanged)
```

If nzbadd fails, the job stays **COMPLETED** (Usenet + local NZB already succeeded). The error is logged; the bot continues.

---

## NNTmux API v2 — NZB upload (English)

Upstream project: [NNTmux / newznab-tmux](https://github.com/NNTmux/newznab-tmux)
([API overview on the README](https://github.com/NNTmux/newznab-tmux#api)).
Authoritative v2 reference:
[NNTmux API version 2 wiki](https://github.com/NNTmux/newznab-tmux/wiki/NNTmux-API-version-2)
(and in-repo `docs/nntmux_api_v2.md`).

API v2 is a **JSON** API under `/api/v2`. Newznab XML clients use **API v1**
(`GET /api/v1/api?t=…`). PyPostX talks to **v2 upload only** (`POST /nzbadd`).

### Endpoint

| Item | Value |
|------|-------|
| Method / path | `POST /api/v2/nzbadd` |
| Content type | `multipart/form-data` |
| Auth | Account **API token** of a verified, enabled user with **`can_post`** |
| Quota | Upload is **excluded** from the v2 read throttle and daily `apirequests` quota; auth and posting rights still apply |

Base URL example: `https://YOUR_HOST/api/v2/nzbadd` (PyPostX conf stores the
host root; `path` defaults to `/api/v2/nzbadd`).

### Multipart fields

| Field | Required | Meaning |
|-------|----------|---------|
| `api_token` | **Yes** | Account API token (v2 contract) |
| `nzb` | **Yes** | Valid `.nzb` file |
| `nfo` | No | Non-empty `.nfo`, **≤ 65 535 bytes**; basename need **not** match the NZB |
| `cat` | No | Echoed in the JSON response; **does not** choose import category |

Official curl (placeholders only):

```bash
curl 'https://YOUR_HOST/api/v2/nzbadd' \
  --form 'api_token=YOUR_API_TOKEN' \
  --form 'nzb=@Release.nzb' \
  --form 'nfo=@scene-info.nfo' \
  --form 'cat=5040'
```

NZB-only upload omits `nfo`. Both files are validated **before** staging; a
partial write is rolled back.

### Success response

HTTP **201**:

```json
{
  "success": true,
  "status": "staged",
  "name": "Release",
  "category": "5040",
  "files": {
    "nzb": {"filename": "Release.nzb", "type": "nzb"},
    "nfo": {"filename": "scene-info.nfo", "type": "nfo"}
  }
}
```

For NZB-only uploads, `files.nfo` is `null`.

`status: "staged"` means **deferred import**, not “already searchable”. On the
indexer host:

```bash
php artisan nntmux:import-nzbs --folder=/path/to/NZB_UPLOAD_FOLDER
php artisan nntmux:import-nfos --folder=/path/to/NZB_UPLOAD_FOLDER
```

Import NZBs first, then NFOs (same folder / manifest).

### Typical errors (JSON)

Controller errors usually look like `{"error":"Missing parameter (api_token)"}`.

| HTTP | Meaning (upload-relevant) |
|-----:|---------------------------|
| 400 | Missing token / invalid NZB or NFO |
| 401 | Wrong credentials or unverified account |
| 403 | Suspended account, or no posting privilege (`can_post`) |
| 405 | Wrong HTTP method (must be `POST`) |
| 429 | Shared/deployment throttle (not the normal v2 read quota) |

### How PyPostX maps to this API

| NNTmux field | PyPostX |
|--------------|---------|
| `api_token` | Conf `apikey` / `api_token` / `api_key` — sent as **both** `api_token` and legacy `apikey` (middleware alias) |
| `nzb` | NZB just written to `output_dir` after Usenet COMPLETED |
| `nfo` | Optional scene NFO beside the release (`upload_nfo = true`) |
| `cat` | Conf `cat` (echo only) |
| Password in NZB | Stripped in memory before upload unless `upload_password_meta = true` |

PyPostX does **not** call v2 search / details / getnzb. Those endpoints are
documented upstream for download clients (Sonarr, Radarr, etc.).

### Related upstream endpoints (context only)

| Path | Methods | Role |
|------|---------|------|
| `/api/v2/capabilities` | GET | Public server capabilities (no token) |
| `/api/v2/search`, `/tv`, `/movies`, `/audio`, `/books`, `/anime` | GET, QUERY | Search / browse |
| `/api/v2/details` | GET, QUERY | One release by GUID |
| `/api/v2/getnzb` | GET | Download NZB by GUID |
| `/api/v2/nzbadd` | **POST** | **Upload** (this page) |

There is also a **v1** Newznab-compatible upload: `POST` / multipart via
`t=nzbadd` on `/api/v1/api` with `apikey`. PyPostX uses **v2 only**.

---

## Configure in `PyPostX.conf`

Master switch on `[newznab]`. One indexer can live in that block; several indexers use `[newznab.name]` (or `[nntmux.name]` / `[indexer.name]`).

```ini
[newznab]
enabled = false
cat = 5000
path = /api/v2/nzbadd
upload_nfo = true
ssl_verify = true
timeout_sec = 60
# Single indexer: set url + apikey here, or use named blocks below.

[newznab.local]
enabled = true
url = http://indexer.example.com
apikey = YOUR_API_KEY

[newznab.backup]
enabled = true
url = https://backup.example.com
apikey = YOUR_OTHER_API_KEY
cat = 2000
```

| Key | Meaning |
|-----|---------|
| `enabled` | Master (`[newznab]`) or per-target. Master `false` = never call any indexer |
| `url` / `host` | Indexer base URL — **scheme required** (`https://…` or `http://…`). No silent `http://` prefix |
| `apikey` | Account API token. Aliases: `api_token`, `api_key` |
| `allow_plaintext` | Required (`true`) for non-loopback `http://` (token travels unencrypted) |
| `upload_password_meta` | `false` (default) strips `<meta type="password">` from the uploaded NZB |
| `cat` | Optional category id (echoed by NNTmux; **does not** choose import category) |
| `path` | API path (default `/api/v2/nzbadd`) |
| `upload_nfo` | If `true`, look for a scene `*.nfo` under the release source and attach it |
| `ssl_verify` | TLS verify for `https://`; `false` only accepted for private/LAN hosts |
| `timeout_sec` | HTTP timeout |

Named blocks inherit unset keys from `[newznab]`. After a successful Usenet post, PyPostX uploads the NZB to every enabled target.

**Secrets:** never commit a live `apikey` or LAN URL. Use placeholders in git; keep values only in local `PyPostX.conf` (gitignored).

### Equivalent curl (what PyPostX sends)

```bash
curl -X POST 'https://indexer.example.com/api/v2/nzbadd' \
  -F 'api_token=YOUR_API_KEY' \
  -F 'apikey=YOUR_API_KEY' \
  -F 'nzb=@/path/to/Release.nzb' \
  -F 'nfo=@/path/to/Release.nfo' \
  -F 'cat=5000'
```

Same contract as the official upload section above; PyPostX adds the legacy
`apikey` field alongside `api_token`.

---

## NFO discovery

When `upload_nfo = true`, before deleting the original (`rm_posted`), the bot looks for:

| Source | Lookup |
|--------|--------|
| Folder release | First `*.nfo` at the top of the folder, else any nested `*.nfo` |
| Single file | Sibling `name.nfo`, else any `*.nfo` in the same directory |

NNTmux rejects empty NFOs and NFOs larger than **65 535** bytes — those are skipped with a warning; the NZB is still uploaded.

---

## Production vs test

| Mode | When | How |
|------|------|-----|
| **Production** | After each Usenet job reaches **COMPLETED** | Automatic — `scheduler` → `upload_after_usenet()` when `[newznab] enabled = true` |
| **Indexer test** | Operator checks that the indexer API works | Manual CLI `pypostx-newznab` / `python -m pypostx.newznab_cli` |
| **Unit tests** | CI / local pytest | `tests/test_newznab.py` against a local mock HTTP server |

Production flow (see also [02-end-to-end-data-flow.md](02-end-to-end-data-flow.md)):

```text
Usenet POST OK → NZB written to output_dir → COMPLETED
        → upload_after_usenet()  (every enabled [newznab…] target)
        → workspace cleanup / optional rm_posted
```

Implemented in `src/pypostx/newznab.py` (`upload_after_usenet` / `post_nzbadd`),
called from `src/pypostx/scheduler.py` after COMPLETED and **before** the
original source is deleted (so an optional scene NFO can still be found).

### Test the indexer (CLI)

Uses the same client as production. Fixtures (fake release, not a real post):

- [`tests/fixtures/newznab/sample.nzb`](../tests/fixtures/newznab/sample.nzb)
- [`tests/fixtures/newznab/sample.nfo`](../tests/fixtures/newznab/sample.nfo)

```bash
# From conf (master enabled; every enabled target unless --target NAME):
python -m pypostx.newznab_cli --conf ./PyPostX.conf \
  --nzb ./tests/fixtures/newznab/sample.nzb \
  --nfo ./tests/fixtures/newznab/sample.nfo

# One named target:
python -m pypostx.newznab_cli --conf ./PyPostX.conf --target local \
  --nzb ./tests/fixtures/newznab/sample.nzb

# Ad-hoc (no conf) — LAN http needs --allow-plaintext:
python -m pypostx.newznab_cli \
  --url http://indexer.example.com \
  --apikey YOUR_API_KEY \
  --allow-plaintext \
  --nzb ./tests/fixtures/newznab/sample.nzb \
  --nfo ./tests/fixtures/newznab/sample.nfo
```

Entry point alias: `pypostx-newznab` (same flags).

### Unit tests (mock server)

```bash
./.venv/bin/pytest tests/test_newznab.py -q
```

These do **not** hit your live indexer; they prove the client, conf parsing, and
multipart shape against a local mock.

---

## Indexer-side import (operator)

After staging (`status: staged`), the release is **not** on the website until import (+ search index) on the NNTmux host. Default upload folder from a typical install:

```bash
cd /var/www/nntmux
php artisan nntmux:import-nzbs --folder=/var/www/nntmux/storage/nzb_upload
php artisan nntmux:import-nfos --folder=/var/www/nntmux/storage/nzb_upload
php artisan nntmux:populate --manticore --releases --parallel=1
```

Replace the folder with your `NZB_UPLOAD_FOLDER` if different. Full install/API notes: [12-nntmux-install.md](12-nntmux-install.md).

The account used for `apikey` must be verified/enabled and allowed to post (`can_post`).

---

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| Nothing uploaded | `[newznab] enabled = true`? Restart bot after conf change |
| `apikey` / url validation error at start | Both required when enabled |
| HTTP 401 / 403 | Wrong token, unverified user, or no post privilege |
| HTTP 400 missing api_token | Upgrade PyPostX (sends both fields) or check indexer version |
| NFO skipped | Missing, empty, symlink, or &gt; 65535 bytes |
| TLS errors on https | Valid cert, or (lab only) `ssl_verify = false` |
| COMPLETED but indexer empty | Check bot log for nzbadd errors; NZB remains in `output_dir` (Usenet job is still COMPLETED) |
| Staged/imported but Browse shows 0 | Run import+populate; ensure the logged-in user has direct `view other` (and other `view *`) permissions — see [12-nntmux-install.md](12-nntmux-install.md) |

---

## Code map

| Module | Role |
|--------|------|
| `src/pypostx/newznab.py` | Multipart client, NFO discovery, `upload_after_usenet` |
| `src/pypostx/newznab_cli.py` | Manual indexer connectivity test (`pypostx-newznab`) |
| `src/pypostx/scheduler.py` | Calls upload after COMPLETED, before source delete |
| `src/pypostx/conf_loader.py` | Parses `[newznab]` / `[newznab.name]` |

---

## Related

- Operations: [03-operations.md](03-operations.md)
- Security / secrets: [SECURITY.md](SECURITY.md) · [04-security.md](04-security.md)
- NNTmux project / API overview: [github.com/NNTmux/newznab-tmux#api](https://github.com/NNTmux/newznab-tmux#api)
- Official v2 reference: [NNTmux API version 2 wiki](https://github.com/NNTmux/newznab-tmux/wiki/NNTmux-API-version-2)
- In-repo spec: [`docs/nntmux_api_v2.md`](https://github.com/NNTmux/newznab-tmux/blob/master/docs/nntmux_api_v2.md)
