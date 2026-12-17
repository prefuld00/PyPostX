# 12. NNTmux (newznab-tmux) installation & API for PyPostX

Operator guide for running [NNTmux / newznab-tmux](https://github.com/NNTmux/newznab-tmux) so PyPostX can push NZBs after a successful Usenet post via **API v2** `POST /api/v2/nzbadd`.

Index: [docs/README.md](README.md) · Client side: [11-newznab-nzbadd.md](11-newznab-nzbadd.md) · Upstream: [Ubuntu Install guide](https://github.com/NNTmux/newznab-tmux/wiki/Ubuntu-Install-guide) · [API v2](https://github.com/NNTmux/newznab-tmux/wiki/NNTmux-API-version-2).

**Secrets:** never put live hostnames, DB passwords, admin passwords, or API tokens in git. Keep them on the indexer host (`.env`, root-only files) and in local `PyPostX.conf` only.

---

## Goal

```text
PyPostX COMPLETED + NZB on disk
        │
        ▼
  POST /api/v2/nzbadd  (api_token)
        │
        ▼
  staged under NZB_UPLOAD_FOLDER
        │
        ▼
  php artisan nntmux:import-nzbs / import-nfos
        │
        ▼
  release visible on the indexer website
```

Staging alone is not enough for the release to appear on the site; import must run (cron or manual).

---

## Phase overview

| Phase | What |
|------:|------|
| 1 | Host inventory (PHP 8.4+, MariaDB, Redis, nginx, Composer, Node, Manticore/ES) |
| 2 | Clone app to `/var/www/nntmux`, create DB user, configure `.env` |
| 3 | `composer install`, `php artisan key:generate`, `php artisan nntmux:deploy-init` |
| 4 | nginx → `public/`, `npm ci` + `npm run build`, Horizon + scheduler |
| 5 | Ensure admin (or poster) has verified account, `can_post`, and an API token |
| 6 | Point PyPostX `[newznab]` at the indexer; test `nzbadd` then import |

---

## Prerequisites (checked against upstream README)

- PHP 8.4+ with extensions required by Composer (cli + fpm)
- MariaDB 10.6+ / MySQL 8+
- Redis
- Composer 2.x, Node 20.19+ (lockfile may prefer Node 22/24)
- nginx (or Apache) serving **only** `/var/www/nntmux/public`
- ManticoreSearch or Elasticsearch (start before `deploy-init`)
- Optional for full indexing: tmux, NNTP credentials, unrar/ffmpeg/mediainfo

Small LAN boards (e.g. Raspberry Pi) can host **nzbadd + import** without heavy Usenet header indexing. Keep concurrency low; set real `NNTP_*` only if you enable tmux indexing.

---

## Install sketch (native)

Commands use placeholders. Adapt paths and package names to the distro.

```bash
# DB
sudo mariadb -e "CREATE DATABASE nntmux CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
sudo mariadb -e "CREATE USER 'nntmux'@'127.0.0.1' IDENTIFIED BY 'YOUR_DB_PASSWORD';"
sudo mariadb -e "GRANT ALL PRIVILEGES ON nntmux.* TO 'nntmux'@'127.0.0.1'; FLUSH PRIVILEGES;"

sudo install -d -o "$USER" -g www-data -m 0755 /var/www/nntmux
git clone https://github.com/NNTmux/newznab-tmux.git /var/www/nntmux
cd /var/www/nntmux
cp .env.example .env
# edit .env — see next section
composer install --no-dev --optimize-autoloader
php artisan key:generate
mkdir -p storage/nzb storage/covers storage/tmp/unrar storage/tmp/unzip \
  storage/nzb_upload storage/logs bootstrap/cache _install
# permissions: deployment user + www-data group, 2775 on storage dirs
php artisan config:clear
php artisan nntmux:deploy-init
npm ci && npm run build
```

Point nginx `root` at `/var/www/nntmux/public`, `client_max_body_size` ≥ NZB upload size (e.g. `100m`), PHP-FPM socket matching your PHP version. Reload nginx + php-fpm.

Scheduler (as the app user):

```cron
* * * * * cd /var/www/nntmux && /usr/bin/php artisan schedule:run >> /dev/null 2>&1
```

Run Horizon under Supervisor (see upstream wiki). For nzbadd-only boards, still start Horizon if queues are used for mail/audit.

---

## `.env` keys that matter for API posting

| Key | Notes |
|-----|--------|
| `APP_URL` | Must match how clients reach the site (`http://…` or `https://…`) |
| `SESSION_SECURE_COOKIE` | `false` for plain HTTP on LAN; `true` with HTTPS |
| `DB_*` / `REDIS_*` | Local services |
| `SEARCH_ENGINE` / `MANTICORE_*` or Elasticsearch | Required for `deploy-init` indexes |
| `ADMIN_USER` / `ADMIN_PASS` / `ADMIN_EMAIL` | Consumed by `deploy-init` |
| `NZB_UPLOAD_FOLDER` | Staging dir for `nzbadd` (e.g. `/var/www/nntmux/storage/nzb_upload/`) |
| `PATH_TO_NZBS` / `COVERS_PATH` | NZB storage after import |
| `NNTP_*` | Needed for Usenet indexing; placeholders OK if you only import uploaded NZBs |

Do not commit `.env`. Prefer root-only copies of generated admin/DB passwords on the host.

---

## API token & posting privileges

1. Log in as the admin created by `deploy-init` (or create a dedicated poster user).
2. Open the user **profile** — NNTmux shows the account **API token** there.
3. Confirm the account is **enabled** and **verified**.
4. Confirm the role allows posting (`can_post`). Admin roles normally can; restricted users need the privilege raised in Admin → roles/users.
5. Optionally raise API rate limits for that account in the admin panel.

CLI helpers (names may vary by revision):

```bash
cd /var/www/nntmux
php artisan nntmux:create-admin          # if you need another admin
php artisan tinker                       # inspect users / regenerate token if needed
```

Store the token only in local `PyPostX.conf` under `[newznab] apikey = …`.

### Smoke tests

```bash
curl -sS 'http://INDEXER_HOST/api/v2/capabilities' | head

curl -sS -X POST 'http://INDEXER_HOST/api/v2/nzbadd' \
  -F 'api_token=YOUR_API_TOKEN' \
  -F 'apikey=YOUR_API_TOKEN' \
  -F 'nzb=@/path/to/Release.nzb' \
  -F 'cat=5000'
# expect HTTP 201 and JSON status "staged"
```

### Make a staged NZB appear on the website

On the NNTmux host (as the app user, e.g. after `sudo -i` or `sudo -u pre`):

```bash
cd /var/www/nntmux
php artisan nntmux:import-nzbs --folder=/var/www/nntmux/storage/nzb_upload
php artisan nntmux:import-nfos --folder=/var/www/nntmux/storage/nzb_upload
php artisan nntmux:populate --manticore --releases --parallel=1
```

- `import-nzbs` / `import-nfos` turn staged API uploads into releases.
- `populate` fills Manticore so text search finds them (details by GUID can work before this).

Alternative for recent rows only: `php artisan nntmux:search-reconcile --since=2h --reindex`.

**Viewing in the web UI:** NNTmux redirects guests to `/login`. Sign in (admin or a normal user), then open `/browse/All`, `/search?id=ReleaseName`, or `/details/{guid}`. Imported API NZBs often land in **Other → Misc** (category id `10`) until naming/categorization improves them.

If Browse shows **0 releases** while `releases` rows exist, the account is missing direct Spatie permissions such as `view other` (NNTmux intersects role ∩ direct permissions for category visibility). As the app user:

```bash
cd /var/www/nntmux
php artisan tinker
>>> $u = App\Models\User::where('username','admin')->first();
>>> $u->givePermissionTo(['view console','view movies','view audio','view pc','view tv','view adult','view books','view other']);
>>> $u->forgetCachedPermissions();
>>> Illuminate\Support\Facades\Cache::forget(App\Models\User::categoryExclusionCacheKey($u->id));
```

Then hard-refresh `/browse/All`.

Schedule the import pair every minute (and optionally populate/reconcile every few minutes) via cron if PyPostX posts often.

---

## PyPostX.conf

```ini
[newznab]
enabled = true
url = http://INDEXER_HOST
apikey = YOUR_API_TOKEN
cat = 5000
path = /api/v2/nzbadd
upload_nfo = true
ssl_verify = true
timeout_sec = 60
```

Details and failure behaviour: [11-newznab-nzbadd.md](11-newznab-nzbadd.md). Template: `PyPostX.conf.example`.

Production: with `[newznab] enabled = true`, the running bot POSTs the NZB
after each successful Usenet job. To **test** the indexer API from the PyPostX
host (sample fixture, not a real release):

```bash
python -m pypostx.newznab_cli --conf /path/to/PyPostX.conf \
  --nzb ./tests/fixtures/newznab/sample.nzb
```

---

## Operations notes

- **LAN HTTP:** fine for a private board; use HTTPS before exposing tokens off-LAN.
- **Disk/RAM:** full indexing wants far more than a small Pi; nzbadd+import is lighter.
- **NNTP:** leave indexing/tmux off until real provider credentials are in `.env`.
- **Backups:** database, `.env`/`APP_KEY`, `storage/nzb`, covers, `_install/install.lock`.
- **Upgrade:** follow the upstream Ubuntu wiki upgrade section; do not re-run `deploy-init` or `nntmux:install` on a live DB.

---

## Troubleshooting

| Symptom | Check |
|---------|--------|
| Web 502 / blank | php-fpm socket path, nginx `root`, `storage/logs` |
| `401` on nzbadd | Wrong/missing `api_token`; unverified user |
| `403` on nzbadd | No `can_post` / suspended account |
| `201 staged` but not on site | Run `import-nzbs` / `import-nfos`; check `NZB_UPLOAD_FOLDER` perms |
| Search empty after import | Manticore/ES up; reindex commands from upstream README |
| PyPostX COMPLETED but no POST | `[newznab] enabled = true`, URL reachable from the bot host |
