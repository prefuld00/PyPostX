# 13. Security audit — 1.6.0

Full hardening audit of PyPostX (phases 1–9).  
Policy and how to run the regression suite: [SECURITY.md](SECURITY.md).  
Operator obfuscation profile: [04-security.md](04-security.md).  
Conf reference: [09-configuration.md](09-configuration.md).

This document does **not** claim absolute security. It records what was attacked,
what was fixed, what was verified, and what remains out of scope or unverified.

**Scope.** Core bot under `src/pypostx/` (config load, RAR/PAR2 prep, NNTP,
NZB, newznab upload, logging, history). Live operator values from
`PyPostX.conf` are never quoted here.

**Roles used.** Senior Security Engineer, Secure Software Architect, Penetration
Tester, Adversarial Code Auditor, Security Regression Test Engineer, Final
Security Reviewer.

**Version under audit.** 1.6.0 (hardening release after 1.5.29).

---

## A — Summary

| Metric | Value |
|--------|-------|
| Pre-known findings (F1–F8 + parser bug) | 9 fixed |
| Found during adversarial audit | 7 (5 security, 1 correctness, 1 weak test) |
| Of those, fixed | 7 |
| Open / residual | see §E |
| Full suite | 237 passed (three consecutive full runs) |
| Security regression file | `tests/test_security.py` (~109 tests) |
| Version bump | 1.5.29 → **1.6.0** |

Most severe new finding: **symlink exfiltration**. A symlink inside a watched
release folder was followed by `rar`, which packed the *target's content*. A
writer with access to `monitor_dir` could therefore publish any file the bot
can read (for example key material) to Usenet. Confirmed empirically before the
fix (`SENSITIVE-KEY-MATERIAL` appeared in the extracted archive).

---

## B — Technical changes by file

### Pre-known findings (F1–F8 + parser)

| ID | Issue | Fix |
|----|-------|-----|
| F1 | RAR password on argv (`-hp…`) readable via `/proc/<pid>/cmdline` | Password on **stdin**; bare `-hp`; `assert_password_not_in_argv`; `-cfg-` blocks `~/.rarrc` / `RAR` env switch injection |
| F2 | Schemeless indexer URL silently became `http://` | Scheme required; bare host rejected |
| F3 | NZB `<meta type="password">` sent to every indexer | Stripped **in memory** before upload; disk NZB unchanged; opt-in `upload_password_meta = true` |
| F4 | Weak TLS / verify-off on public hosts | TLS 1.2 floor; `ssl_verify = false` only for private hosts |
| F5 | `nntp_ssl = false` without explicit opt-in | Requires `nntp_allow_plaintext = true`; verified TLS contexts with hostname check |
| F6 | Incomplete secret scrubbing | More shapes + encodings (URL, JSON, HTML, unicode-escape); logging filter; idempotent redaction |
| F7 | World/group-readable or symlinked conf accepted | `assert_conf_file_secure`: real file, owner match, no `0o077` bits |
| F8 | Parse/startup errors echoed values | Errors hide values; `main` prints `scrub_secrets(str(exc))` |
| Parser | `#` inside a password truncated the value | Quote-aware `_strip_inline_comment` (comment only after whitespace / at column 0) |
| Extra | Duplicate keys silently took last value | Per-block duplicate rejection |
| Extra | History CSV formula injection | Cells starting with `= + - @` / tab / CR prefixed |

### Files touched in hardening

| File | Change |
|------|--------|
| `src/pypostx/processes.py` | `stdin_data`, `merge_stderr`; **drain stdout after child exit** (was truncating under load) |
| `src/pypostx/rar.py` | stdin password, `-cfg-`, `-ol`, refuse trees with symlinks |
| `src/pypostx/integrity.py` | same RAR password path; random per-run integrity password (no shared constant) |
| `src/pypostx/workspace.py` | refuse symlink trees; `copytree(..., symlinks=True)` so links are never dereferenced |
| `src/pypostx/utils.py` | scrubbing patterns; `is_loopback_host` / `is_private_host` / `host_from_url`; `assert_tree_without_symlinks` |
| `src/pypostx/nzb.py` | password-meta strip for any attribute order / self-closing form |
| `src/pypostx/newznab.py` | transport asserts, redirect refusal, proxy ignore, TLS floor, capped reads, fail-closed post-strip check, `safe_display_url` |
| `src/pypostx/settings.py` | `allow_plaintext`, `upload_password_meta`, `nntp_allow_plaintext`; group name control-char rejection |
| `src/pypostx/conf_loader.py` | secure conf file checks; safer errors; new keys; no `[newznab]` → disabled |
| `src/pypostx/connections.py` / `nntp.py` | plaintext opt-in; TLS floor; `_send_line` refuses embedded newlines |
| `src/pypostx/article.py` | `assert_header_value_safe` (CR/LF/NUL in From / Newsgroups / Subject / Message-ID) |
| `src/pypostx/history.py` | CSV formula neutralization |
| `src/pypostx/main.py` | scrubbed startup errors |
| `src/pypostx/newznab_cli.py` | Indexer connectivity test CLI (`--allow-plaintext`, `--upload-password-meta`); production upload remains automatic after COMPLETED |
| `PyPostX.conf.example`, `lang/*.conf`, docs | placeholders only for new keys |

Secure-default rules applied throughout: least privilege, defense in depth,
fail closed, no automatic security downgrade, no logging-only “mitigations”.

---

## C — Adversarial audit

Attacks run **against the fixes themselves**, not only against the original
code.

### Held

- Host classification: `http://127.0.0.1@evil.com`, decimal/hex IP literals,
  suffix tricks (`127.0.0.1.evil.com`) did not pass as loopback/private.
- Non-HTTP(S) schemes (`file:`, `ftp:`, `gopher:`, `javascript:`) rejected.
- Multipart field names are constants; boundary is random — an API key cannot
  inject an extra form part.
- yEnc body already handles leading-dot / NNTP terminator hazards.

### Broken (then fixed)

| ID | Severity | Finding | Fix |
|----|----------|---------|-----|
| Neu-1 | Medium | Symlink in release → packed/uploaded **target content** (`rar` + `stage_source`) | Refuse trees with symlinks; `-ol`; `copytree(symlinks=True)` |
| Neu-2 | Low/Medium | `strip_password_meta` missed `<meta value="…" type="password"/>` | Broader regex + fail-closed check in `post_nzbadd` |
| Neu-3 | Low | Scrubbing missed `<password>X</password>` and `creds=[X]` | Extra patterns + `creds` keyword; idempotent redact |
| Neu-4 | Low | `upload_after_usenet` logged full `target.url` (userinfo/query) | `safe_display_url` → scheme/host/port only |
| Neu-5 | High (NNTP) | Poster / newsgroup with CR/LF injected headers (`Control: cancel …`) | Validate groups; refuse unsafe header values; refuse commands with embedded newlines |
| Neu-6 | Medium (correctness) | `run_process` stopped reading when the child exited → **empty stdout under load** (181/300); RAR member listing would look empty | Drain pipe after exit (bounded) |
| Neu-7 | Test quality | Multipart filename assert ended with `… or True` | Replaced with a real assertion |

Neu-5 was demonstrated live: a poster of
`Me <m@e.com>\r\nControl: cancel <victim@news>` produced a real `Control:`
header on the article. Neu-6 was demonstrated under a thread-pool stress test
before and after the drain fix (0/600 mismatches after).

---

## D — Test status and tools actually run

| Tool | Result |
|------|--------|
| `pytest` (`.venv/bin/pytest tests/`) | **237 passed**, three consecutive full runs |
| `bandit -r src/pypostx` | 0 High; 4 Medium (B608 SQL) — reviewed as false positives (column names from a fixed allow-list, values bound) |
| `ruff check --select S` | Mostly S101/S110/S603 accepted; no actionable injection left unfixed |
| `pip-audit` | 12 known issues in **venv `pip` only**; project runtime deps = `[]` |

**Not installed / not run:** mypy, pyright, Semgrep, Gitleaks, coverage.
Those checks are **not verified**.

### How tests exercise real mechanisms

- RAR: real `rar` binary when present (`/proc/<pid>/cmdline` probe for F1).
- HTTP: local `HTTPServer` for redirects, body size, proxy ignore, multi-target.
- Conf: real file modes and symlinks for F7.
- Only two intentional mocks: env proxy vars, and a deliberately broken stripper
  to prove the fail-closed path in `post_nzbadd`. Neither mock bypasses the
  mechanism under test.

See [SECURITY.md](SECURITY.md) for the test inventory and how to run it.

---

## E — Residual risks

| Risk | Status | Notes |
|------|--------|-------|
| Upload against a **live** indexer | **Open / not verified** | Only a local mock HTTP server was used |
| Plaintext HTTP to a LAN indexer | **Residual (opt-in)** | Allowed only with `allow_plaintext = true`; API token travels unencrypted on that LAN |
| TOCTOU between symlink check and pack | **Mitigated, not fully verified** | Second layer is rar `-ol` behaviour |
| Writer on `monitor_dir` chooses payload | **By design** | Hardening limits *how* secrets leak, not *what* a trusted drop folder may contain |
| Provider `Injection-Info` / account tracing | **Out of scope** | Operator / provider; see [04-security.md](04-security.md) |
| Host compromise (root reads conf/DB/NZB) | **Out of scope** | Standard host hardening |

---

## F — Final assessment

Status labels used below (only these):

- **FIXED AND VERIFIED**
- **FIXED, NOT FULLY VERIFIED**
- **RESIDUAL RISK**
- **OPEN**
- **NOT INVESTIGATED**

| Area | Status |
|------|--------|
| F1 password on argv; F3 password meta; F7 conf permissions; F8 value echo; `#` in passwords; duplicate keys | FIXED AND VERIFIED |
| F2 scheme enforcement; F4/F5 TLS and plaintext rules | FIXED AND VERIFIED |
| F6 scrubbing; history CSV injection | FIXED AND VERIFIED |
| Symlink exfiltration (rar + staging); NNTP header/command injection; URL logging; subprocess output loss | FIXED AND VERIFIED |
| TOCTOU window before packing | FIXED, NOT FULLY VERIFIED |
| Plaintext HTTP to LAN indexer | RESIDUAL RISK |
| Live indexer upload | OPEN |
| mypy / pyright / Semgrep / Gitleaks / coverage | NOT INVESTIGATED |

Absolute security is not claimed. Several of the findings above only appeared
when the already-“finished” fixes were attacked again.

---

## Operator checklist after 1.6.0

1. Ensure `PyPostX.conf` is mode `600`, a real file (not a symlink), owned by
   the bot user.
2. Keep `ssl = true` on `[server]` unless you set `allow_plaintext = true` and
   accept cleartext NNTP.
3. Indexer `url` must include `https://` or `http://`. Non-loopback `http://`
   needs `allow_plaintext = true`.
4. Leave `upload_password_meta = false` unless you deliberately want the
   indexer to receive the RAR password.
5. Do not put symlinks inside release folders under `monitor_dir` — the job
   will be refused.
6. Re-run `./.venv/bin/pytest tests/test_security.py` after changes to NNTP,
   conf loading, packing, or newznab upload.
