# Security policy

Canonical security **reporting**, **posture**, and **security-test** page for
PyPostX.  
Full 1.6.0 hardening audit: [13-security-audit.md](13-security-audit.md).  
Operator obfuscation / encryption profile: [04-security.md](04-security.md).  
Conf locked keys: [09-configuration.md](09-configuration.md).

---

## Supported versions

Security fixes are applied to the current release on the default branch. See
[CHANGELOG.md](../CHANGELOG.md) for the latest version.

## Reporting a vulnerability

Please **do not** open a public GitHub issue for security problems that could
expose credentials, allow unauthorized access, or leak posted content.

Preferred options:

1. **GitHub private vulnerability reporting** — use *Security* → *Report a
   vulnerability* on this repository (if enabled).
2. If that is unavailable, open a **private** contact with the maintainer (for
   example a draft security advisory) and describe the issue without pasting
   secrets.

Include:

- Affected version (`./pypostx --version`)
- What you expected vs. what happened
- Steps to reproduce on a **throwaway** test setup
- Impact (credential leak, unsafe delete, TLS bypass, etc.)

## What not to include

Never paste into issues, PRs, or advisories:

- Live `PyPostX.conf` contents (NNTP host/user/password, personal paths)
- RAR passwords from `data/pypostx_history.csv`, SQLite, or NZB meta
- Real home directories or provider account identifiers

Use placeholders only (`news.example.com`, `/path/to/…`, `YOUR_USER`).

---

## Security posture (core bot)

PyPostX is designed as a **local operator tool**: one trusted admin, local
filesystem, NNTP over TLS. It is not a multi-tenant web service.

| Area | Control |
|------|---------|
| Config secrets | Live `PyPostX.conf` is **required**, **gitignored**; template is placeholders only. Startup refuses symlinked, foreign-owned, or group/world-readable conf (`0600`). |
| Security locks | `COMPRESS` / `GEN_PASS` / `OBFUSCATE` / file modes forced from `src/pypostx/config.py` — cannot be weakened via conf |
| NNTP TLS | Default context verifies certificates and hostnames; TLS 1.2 floor. `nntp_ssl = false` requires `nntp_allow_plaintext = true` |
| Indexer HTTP | Explicit URL scheme; plaintext non-loopback needs `allow_plaintext = true`; redirects refused; env proxies ignored; response size capped; TLS 1.2 floor |
| RAR password | Passed on **stdin** (`-hp` without a value), never on argv; `-cfg-` blocks `~/.rarrc` / `RAR` env switch injection |
| NZB password meta | Stripped in memory before indexer upload; fail-closed if it survives; opt-in `upload_password_meta = true` |
| Secret scrubbing | Known secrets and common shapes (AUTHINFO PASS, Bearer, XML, encodings) stripped from logs, exceptions, and `--status` |
| File modes | History CSV, SQLite, NZB, status → `0600`; workspaces → `0700` (modes locked) |
| Subprocesses | Argument lists only (`shell=False`); stdout drained after exit so listings are not truncated |
| Symlinks | Monitor / SFV / workspace / upload / error-move refuse symlink sources; **release trees with symlinks are rejected** before pack/stage (`-ol` as second layer) |
| NNTP headers | Poster / newsgroup / subject values with CR/LF/NUL refused; commands with embedded newlines refused |
| Path containment | Workspace and `safe_rmtree` require paths under expected parents |
| History CSV | Cells starting with `= + - @` / tab / CR are neutralized |
| Single instance | `fcntl` exclusive lock on `data/pypostx.lock` |
| NZB index | Only Message-IDs that received POST `240` (and STAT `223` when post-check is on) |

Obfuscation hides release **names** on the wire. It does **not** hide the NNTP
posting account from the provider (`Injection-Info` / account logs). See
[04-security.md](04-security.md).

### Residual risks (operator-owned)

| Risk | Mitigation |
|------|------------|
| RAR password stored in SQLite, history CSV, on-disk NZB `<meta type="password">` | Protect `data/` and `output_dir`; treat NZBs as secret. Indexer copies are stripped unless you opt in. |
| Plaintext HTTP to a LAN indexer (`allow_plaintext = true`) | Prefer `https://`. Accept that the API token travels unencrypted on that LAN. |
| `nntp_ssl = false` | Requires `nntp_allow_plaintext = true` — **do not** disable TLS in production |
| Writer on `monitor_dir` chooses the payload | Dedicated OS user; restrict who can drop releases |
| Provider tracing / court disclosure | Crypto-payable account + VPN are operator-side; not enforced by PyPostX |
| Host compromise | Full access to conf, DB, NZBs, and NNTP sessions — standard host hardening applies |
| Live indexer upload path | Exercised against a local mock server in CI/tests; confirm once against your own indexer |

Full disposition table: [13-security-audit.md](13-security-audit.md) §E–F.

---

## Security posture (`scripts/qbit-hardlink.sh`)

Completion helper for 0DAY / qBittorrent → `monitor_dir` hardlinks. Guide:
[10-qbittorrent-0day.md](10-qbittorrent-0day.md).

Current operator script is **v1.3.0** (restored working behaviour). A stricter
v1.4.0 allowlist (`ALLOWED_SOURCE_ROOTS`) was tried and rolled back because it
broke an already-working local setup when placeholders replaced real paths.

| Control (v1.3.0) | Detail |
|------------------|--------|
| Destination | `BASE_TARGET_DIR/<release>/…` hardlinks of full torrent contents |
| Same filesystem | Hardlinks only; `EXDEV` if download path and `BASE_TARGET_DIR` differ by device |
| Relpath sanitize | Unsafe `..` segments rejected |
| Lock | Global `flock` around the link phase |

Configure `BASE_TARGET_DIR` locally — never commit real paths into docs.

---

## Security tests

Regression suite for every hardening measure above (and the adversarial
findings from the 1.6.0 audit). Source:

```text
tests/test_security.py
```

These tests exercise **real code paths** wherever possible: the real `rar`
binary when installed, a local HTTP server for indexer uploads, and real file
modes for conf permission checks. Mocks are used only to set environment
variables or to prove a fail-closed path — they must not bypass the mechanism
under test.

### How to run

From the project root, with the project venv:

```bash
./.venv/bin/pytest tests/test_security.py -q
./.venv/bin/pytest tests/ -q          # full suite (includes unit + security)
```

Some RAR tests are skipped when `rar` is not on `PATH`
(`@pytest.mark.skipif(shutil.which("rar") is None, …)`). Install `rar` locally
to exercise those paths.

### Inventory by area

| Area | What is asserted | Representative tests |
|------|------------------|----------------------|
| **F1 — secrets never on argv** | `-hp` without value; password absent from argv; `/proc/<pid>/cmdline` clean while stdin carries the secret; `-cfg-` present; encrypted archive still opens | `test_f1_rar_argv_has_no_password`, `test_f1_password_reaches_stdin_not_cmdline`, `test_f1_stdin_password_still_encrypts_archive` |
| **F2 — no silent transport downgrade** | Schemeless URL rejected; non-loopback `http://` needs `allow_plaintext`; loopback allowed without opt-in | `test_f2_missing_scheme_is_rejected`, `test_f2_plaintext_needs_explicit_optin`, `test_f2_loopback_plaintext_is_allowed_without_optin` |
| **F3 — password meta not sent to indexers** | Strip removes secret; upload body has no password by default; opt-in keeps it; on-disk NZB unchanged; refuse upload if strip fails | `test_f3_upload_strips_password_by_default`, `test_f3_on_disk_nzb_is_untouched`, `test_upload_refuses_when_password_meta_survives`, `test_password_meta_is_stripped_in_any_attribute_order` |
| **F4 / F5 — TLS / NNTP** | `ssl_verify=false` only for private hosts; host names not trusted as private; plaintext NNTP needs opt-in; default context verifies + TLS 1.2 | `test_f4_ssl_verify_off_refused_for_public_host`, `test_f5_plaintext_nntp_requires_optin`, `test_f5_default_nntp_context_is_strict` |
| **F6 — scrubbing** | Common shapes + encodings redacted; empty secret does not wipe logs; logging filter covers registered secrets; XML/`creds` shapes; idempotent | `test_f6_patterns_redact_common_shapes`, `test_f6_known_secret_redacted_in_every_encoding`, `test_scrubbing_covers_xml_and_bracket_shapes` |
| **F7 — conf permissions** | World/group bits and symlinked conf refused; `0600` accepted | `test_f7_world_readable_conf_is_refused`, `test_f7_symlinked_conf_is_refused`, `test_f7_private_conf_is_accepted` |
| **F8 — errors hide values** | Bad-value messages omit the value; startup prints scrubbed text | `test_f8_bad_value_error_hides_the_value`, `test_f8_main_scrubs_startup_errors` |
| **Config parser** | `#` inside passwords kept; real inline comments stripped; duplicates and locked keys rejected | `test_parser_keeps_hash_inside_password`, `test_parser_rejects_duplicate_keys`, `test_parser_rejects_locked_security_key` |
| **Filesystem** | Archive-name traversal refused; `safe_unlink` / `safe_rmtree` refuse symlink escapes; history CSV formula injection neutralized | `test_archive_name_rejects_traversal_shapes`, `test_safe_rmtree_refuses_escape_via_symlinked_child`, `test_history_csv_injection_is_neutralized` |
| **HTTP client** | Redirects refused (victim not hit); oversized body rejected; env proxies ignored; API key not in URL; multi-target key isolation; symlink NZB/NFO refused; multipart filename sanitized; NFO size limit; no shell | `test_http_redirect_is_refused_and_credentials_not_replayed`, `test_env_proxy_is_ignored`, `test_multipart_filename_cannot_break_out_of_header`, `test_subprocess_runner_never_uses_a_shell` |
| **Symlink exfiltration** | Trees with symlinks rejected before pack/stage; plain trees (incl. hardlinks) accepted; `-ol` second layer does not pack target content | `test_rar_refuses_source_tree_with_symlink`, `test_staging_never_dereferences_a_symlink`, `test_rar_stores_links_as_links_even_if_one_slips_through` |
| **NNTP injection** | Poster/newsgroup with CR/LF rejected; clean poster still builds; command with embedded newline refused; error text does not echo password | `test_poster_with_crlf_cannot_add_headers`, `test_newsgroup_with_control_characters_is_rejected`, `test_nntp_command_with_newline_is_refused` |
| **URL logging** | Display URL drops userinfo and query; upload logs do not contain the API key | `test_logged_url_drops_userinfo_and_query`, `test_upload_after_usenet_does_not_log_credentials` |
| **Subprocess output** | Under concurrent load, full stdout is returned (RAR listings must not look empty) | `test_process_output_is_complete_under_load` |

### Rules for contributors

- Do **not** weaken or skip these tests to make a change pass.
- Do **not** invent passing results — if a test fails, fix the code or document
  a verified residual risk in [13-security-audit.md](13-security-audit.md).
- Prefer real binaries and local servers over mocks. If a mock is required,
  assert that the guarded path still runs.
- After changing NNTP, conf loading, packing, scrubbing, or newznab upload,
  re-run `tests/test_security.py` before claiming the change is safe.

---

## Earlier review notes

### Hardlink helper (2026-12-16)

| Severity | Finding | Disposition |
|----------|---------|-------------|
| Medium | `%F` had no download-root allowlist — any same-fs path could be staged into `monitor_dir` | **Accepted residual** — stricter allowlist (v1.4.0) broke a working operator setup; script restored to v1.3.0 |
| Medium | `ln -f` replaced differing inodes on name collision (mixed payload risk) | Residual in v1.3.0 (`ln -f` kept for the previous working behaviour) |
| Low | Destination path components could be symlinks | Residual in v1.3.0 |
| Low | Global `flock` held across content wait (head-of-line blocking) | Residual in v1.3.0 |

### Core bot hardening (2026-12-16, release 1.6.0)

Full findings, adversarial re-attacks, tool results, and residual risks:
[13-security-audit.md](13-security-audit.md).

Re-audit after material changes to NNTP, conf loading, packing, scrubbing,
newznab upload, or the hardlink script.

---

## Operator notes

- Day-to-day NNTP and path settings: local `PyPostX.conf` (gitignored).
- Obfuscation / encryption / secret file modes: `src/pypostx/config.py` only.
- Conf must be mode `600`, a real file, owned by the bot user.
- Full threat notes (Injection-Info, crypto billing, VPN): [04-security.md](04-security.md).
- Hardening audit: [13-security-audit.md](13-security-audit.md).
