# 4. Security

**Canonical** documentation for encryption, random names, and Usenet obfuscation.  
Operator sizes (`rar_size`, `par2_pct`, `article_size`) → [06-rar-par2.md](06-rar-par2.md).  
Index: [docs/README.md](README.md).

PyPostX separates **what the operator configures** from **what the upload must never leak**.

| Layer | File | Purpose |
|-------|------|---------|
| Operator | `PyPostX.conf` | Paths, NNTP `[server]`, groups, volume/PAR2/article sizes, threads, disk gate, logging |
| Security (locked) | `src/pypostx/config.py` | Archive encryption, random names/passwords, Usenet header & yEnc obfuscation |

After every conf load, `apply_security_lock()` re-applies the constants from `config.py`.  
Those keys **cannot** be set or disabled in `PyPostX.conf` (rejected at parse time).

> Edit security flags only in `config.py`. Prefer keeping the defaults: encrypted RAR + full article obfuscation.

---

## Pipeline (security view)

```text
  release in monitor_dir
           │
           ▼
   SFV preflight                 ← operator: sfv_preflight_check
           │
           ▼
   random workspace name         ← GEN_NAME / LENGTH_NAME
           │
           ▼
   encrypted RAR volumes         ← COMPRESS + GEN_PASS + LENGTH_PASS
                                   RAR_EXTRA_OPTIONS / RAR_NO_ROOT_FOLDER
                                   volume size ← rar_size (conf) → see 06
           │
           ▼
   PAR2 recovery                 ← par2_pct / gen_par2 (conf) → see 06
           │
           ▼
   NNTP articles (yEnc)          ← OBFUSCATE · GEN_FROM · MSG_ID_SIGNATURE
                                   FROM_LOCAL_LENGTH · YENC_*
                                   chunk size ← article_size (conf) → see 06
           │
           ▼
   NZB → output_dir              ← real release basename + password meta
```

---

## Locked profile — `config.py`

Defaults below are the production security posture.

### Archive encryption & naming

| Constant | Default | Role |
|----------|---------|------|
| `COMPRESS` | `True` | Build RAR volumes instead of posting the raw release. Folder sources **require** this. |
| `GEN_NAME` | `True` | Archive / workspace name is a random alphanumeric token — not the scene folder name. |
| `GEN_PASS` | `True` | One-shot RAR password via `rar -hp…` (header + data encryption). |
| `LENGTH_NAME` | `50` | Length of the random archive name when `GEN_NAME` is on. |
| `LENGTH_PASS` | `99` | Length of the random RAR password when `GEN_PASS` is on. |
| `RAR_EXTRA_OPTIONS` | `("-ep1", "-m0")` | Extra `rar` argv: paths without drive/root; store-only. |
| `RAR_NO_ROOT_FOLDER` | `True` | Pack **folder contents** only (flat members for scene SFV after extract). |

**Alphabet.** Random tokens use `RANDOM_ALPHABET` (`A–Z`, `a–z`, `0–9`) via `secrets`-backed generators.

**Where the RAR password is stored.** SQLite (`archive_password`, mode `0600`), the history CSV (`0600`, written at `COMPLETED`), and the NZB (`<meta type="password">`). Anyone who has the NZB can read that password.

**Where it is not written.** Logs, `--status` / status JSON, and exception text. `SecretFilter` / `scrub_secrets()` also strip `-hp…` and `AUTHINFO PASS`.

**What the NZB shows.** Filename = **original** release basename. The head carries the RAR password. The random RAR name stays on the workspace only.

```text
monitor:   My.Release.2024-GROUP/
workspace: usenet_tmp/<LENGTH_NAME random>/
archive:   <same>.part….rar
password:  <LENGTH_PASS random>  → SQLite, history CSV, NZB meta
NZB:       My.Release.2024-GROUP.nzb
```

### Usenet article obfuscation

| Constant | Default | Role |
|----------|---------|------|
| `OBFUSCATE` | `True` | Per-article: UUID Subject, Message-ID `@signature`, random From, random yEnc `name=` (no real filename on the wire). |
| `GEN_FROM` | `True` | Job-level From for NZB poster metadata. With `OBFUSCATE`, each article still gets its **own** random From on NNTP. |
| `MSG_ID_SIGNATURE` | `"PyPostX"` | Domain of Message-ID / generated From host part. |
| `FROM_LOCAL_LENGTH` | `13` | Local-part length of generated From addresses. |
| `YENC_LINE_LENGTH` | `128` | Max yEnc line length (bytes). |
| `YENC_NAME_MIN_LENGTH` | `32` | Min length of per-article random yEnc `name=`. |
| `YENC_NAME_MAX_LENGTH` | `62` | Max length of that `name=` (no extension). |

Conceptual article when `OBFUSCATE` is on:

```text
From: <FROM_LOCAL_LENGTH-random>@PyPostX
Newsgroups: …
Subject: <uuid>
Message-ID: <<uuid>@PyPostX>

=ybegin … name=<YENC_NAME_MIN..MAX random>
… yEnc payload …
=yend …
```

| `GEN_FROM` | `OBFUSCATE` | NNTP From | NZB poster field |
|------------|-------------|-----------|------------------|
| on | on | fresh random **per article** | job-level random From |
| on | off | job-level From | same |
| off | on | fresh random per article | may be unused |

**yEnc is transport encoding only** (not encryption). Encryption is solely RAR `-hp`.

### Provider tracing (`Injection-Info` / `X-Trace`)

Client-side obfuscation hides **release names and article cosmetics**. It does **not** hide the fact that a given NNTP account injected the articles.

When a provider accepts `POST`, it acts as the **injecting agent**. Per Netnews practice it typically:

1. Strips any client-supplied tracing headers (e.g. forged `Injection-Info`, legacy `NNTP-Posting-Host`).
2. Adds its own **`Injection-Info`** (and often related fields historically seen as **`X-Trace`**, complaints addresses, or similar).

Those headers identify the **injection path** (provider / injection host). They may also carry opaque tokens that the provider can map to the **authenticated posting account** and session metadata (including the network address used for the upload). Downstream peers see whatever the injector published; the provider itself retains account and connection records independently of header cosmetics.

| Identifier | What PyPostX controls | Traceability |
|------------|----------------------|--------------|
| Subject / yEnc `name=` / random archive name | Yes (`OBFUSCATE`, `GEN_NAME`) | Not derived from the release name; not reversible to the original basename |
| Message-ID | Yes (UUID + `MSG_ID_SIGNATURE`) | Stable article handle only — not a civil identity by itself |
| NZB basename | Uses the **original** release name | Anyone with the NZB knows the release title |
| `Injection-Info` / `X-Trace` | **No** — added by the posting provider | Links articles to that provider’s injection logs / account |
| NNTP `AUTHINFO` session | Operator credentials in `PyPostX.conf` | Provider knows which customer posted |

**Implication.** Obfuscation reduces **content naming** exposure on the wire. It does **not** prevent a posting provider (or a party with lawful access to that provider’s records) from associating uploaded Message-IDs with a customer account. PyPostX cannot disable or rewrite provider injection headers.

#### Documented compulsory disclosure (example: Eweka / BREIN)

Dutch courts have ordered Usenet providers — including **Eweka** — to hand over **subscriber-identifying data** for accounts linked to alleged large-scale uploads. Public reporting of those cases includes:

- [The Register (2016)](https://www.theregister.com/offbeat/2016/06/23/dutch-court-says-brein-should-get-e-book-uploaders-names/1418271) — Haarlem court: Eweka and Usenetter ordered to disclose subscriber details (including upload IP addresses and contact data where known) to anti-piracy group BREIN over alleged e-book uploads.
- [PONT | Data&Privacy (2017)](https://privacy-web.nl/artikelen/usenetprovider-eweka-moet-gegevens-van-gebruiker-aan-brein-verstrekken/) — Eweka ordered to provide customer data for a former uploader identified via binary headers as posting through Eweka (alias reported as “Badfan69”); court held BREIN’s interest outweighed the uploader’s privacy in that dispute.
- [Tweakers (2017)](https://tweakers.net/nieuws/125655/usenetprovider-eweka-moet-gegevens-van-gebruiker-aan-brein-verstrekken.html) — same Eweka / BREIN disclosure order (headers → provider → account).
- [Emerce (2017)](https://www.emerce.nl/nieuws/usenetprovider-eweka-moet-persoonsgegevens-overleggen) — Rechtbank Noord-Holland: Eweka must supply identifying data (including IP and e-mail) under daily penalty for non-compliance; the court rejected the “neutral intermediary needs a prior judgment before any disclosure” defence in that case.

These reports illustrate a concrete risk model: **article headers → injecting provider → customer records → court-ordered disclosure**. Outcomes depend on jurisdiction and facts; they are cited here as operational background, not legal advice.

#### Account payment and network path (outside PyPostX)

PyPostX only speaks NNTP with the credentials in `PyPostX.conf`. It does **not** choose your provider, payment method, or IP path.

Operators who treat **compulsory subscriber disclosure** as in-scope for their threat model should therefore:

1. **Prefer a Usenet provider that accepts cryptocurrency payment** (so the posting account is not tied to a conventional card/bank KYC trail where that matters to you).
2. **Route all posting traffic through a trustworthy VPN** (so the address seen by the injector is the VPN egress, not the operator’s home/ISP address).

**Example providers that accept cryptocurrency** (not endorsements; confirm the current coins and checkout yourself). A community list is kept in [r/usenet: providers who accept crypto](https://www.reddit.com/r/usenet/comments/zfjo7i/list_of_providers_who_accept_crypto_as_payment/). Entries below are taken from that thread: thirteen coins via direct payment.

| Provider | Direct crypto checkout |
|----------|------------------------|
| Frugal Usenet | https://billing.frugalusenet.com/agreement/crypto |
| Blocknews | https://blocknews.net/cryptos/ |
| UsenetNews (UsenetExpress, Usenet.Farm, ViperNews) | https://usenetnews.net/crypto.html |

**Example VPNs that advertise a no-logs policy** (not endorsements; verify current policy, jurisdiction, and audits yourself):

| Provider | Site |
|----------|------|
| AirVPN | https://airvpn.org/ |
| Mullvad VPN | https://mullvad.net/ |
| Proton VPN | https://protonvpn.com/ |
| ExpressVPN | https://www.expressvpn.com/ |
| Surfshark | https://surfshark.com/ |
| hide.me | https://hide.me/ |

Vendor “no logs” claims are marketing and/or audit statements — they are **not** a guarantee against all legal or technical disclosure, and they do **not** remove the Usenet provider’s own account records.

Neither crypto billing nor VPN use is implemented or enforced by PyPostX. Both are operator-side controls that sit **beside** `OBFUSCATE` / RAR encryption. Skipping them leaves the usual provider-side linkage (account + session address) intact even when article names are fully obfuscated.

---

## Operator vs security (sizes)

| Concern | Where | Doc |
|---------|-------|-----|
| Encrypt + random archive name | `config.py` | this page |
| Folder layout inside RAR | `config.py` | this page |
| RAR volume size / PAR2 % / article bytes | `PyPostX.conf` | [06-rar-par2.md](06-rar-par2.md) |
| Header / yEnc anonymity | `config.py` | this page |
| Provider `Injection-Info` / account tracing | NNTP provider (not configurable here) | this page (§ Provider tracing) |
| Provider disclosure risk; crypto billing; VPN path | Operator (provider choice / network) | this page (§ Provider tracing) |

---

## Operator & runtime hygiene

- Production NNTP uses TLS (typically port 563) with **certificate verification**. `CERT_NONE` is not used in production.
- Create local **`PyPostX.conf`** from `PyPostX.conf.example`. The bot **will not start** without it. Never commit real credentials; docs use placeholders only. Empty NNTP user/password → exit at startup.
- Logging default `INFO`; `--fulldebug` for full trace. Secrets scrubbed at every level.
- History CSV, SQLite, NZB, status: mode `0600`. Workspaces `0700`.
- Subprocesses: argument lists (`shell=False`). Path helpers refuse symlink escapes.

---

## Hardened boundaries (1.6.0)

These are enforced in code, not by convention — each one fails the operation instead of continuing in a weaker mode.

| Boundary | Behaviour |
|----------|-----------|
| RAR password | Passed on **stdin** (`-hp` with no value), never in argv, so other local users cannot read it from `/proc/<pid>/cmdline`. `-cfg-` blocks switches injected via `~/.rarrc` or the `RAR` environment variable. |
| Symlinks in a release | Rejected before packing or staging. `rar` and `copytree` follow links and would upload the **target's** content; `-ol` and `copytree(symlinks=True)` are the second layer. |
| NZB password meta | Removed in memory from the indexer copy; the upload aborts if it survives. The NZB on disk keeps it. |
| Indexer transport | Explicit scheme required, no silent `http://` fallback, plaintext to a non-loopback host needs `allow_plaintext = true`, `ssl_verify = false` only for private hosts, redirects refused, proxies ignored, TLS 1.2 floor, capped response size. |
| NNTP transport | `ssl = false` needs `nntp_allow_plaintext = true`; TLS contexts verify certificate and hostname with a TLS 1.2 floor. |
| Header injection | A poster or newsgroup containing CR/LF is rejected at config validation and again when the article is built; the connection refuses any command with an embedded newline. |
| `PyPostX.conf` | Must be a real file, owned by the running user, mode `0600` — otherwise the bot does not start. |
| Log output | Secrets are scrubbed in their URL, JSON, HTML and unicode-escaped forms; parse errors never echo the offending value; indexer URLs are logged as scheme/host/port only. |
| History CSV | Cells starting with `=`, `+`, `-` or `@` are quoted (no spreadsheet formula injection). |

What this does **not** cover: the provider still sees your account and `Injection-Info`, and anyone who can write into `monitor_dir` can still decide *what* gets uploaded.

---

## Editing checklist

1. Security behaviour → **`src/pypostx/config.py`**, restart.  
2. Paths / server / sizes → **`PyPostX.conf`**, restart.  
3. Locked keys in conf are rejected (including `history_mode` / `db_mode` — always `0600`).  
4. Keep `COMPRESS`, `GEN_PASS`, and `OBFUSCATE` enabled for production-grade naming obfuscation (remember: provider `Injection-Info` / account tracing is out of scope — see above).
