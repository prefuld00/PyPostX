"""Security regression tests.

One or more tests per hardening measure (F1-F8) plus the adversarial cases
found while trying to bypass them. These exercise the real code paths: the
HTTP tests run against a local server, the RAR tests run the real binary when
it is installed, and the permission tests use real file modes.
"""

from __future__ import annotations

import json
import os
import shutil
import ssl
import stat
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from pypostx.conf_loader import assert_conf_file_secure, load_settings, parse_conf_file
from pypostx.history import HistoryWriter
from pypostx.jobs import Job, JobState
from pypostx.newznab import (
    NewznabError,
    assert_transport_allowed,
    build_nzbadd_url,
    normalize_indexer_url,
    post_nzbadd,
    upload_after_usenet,
)
from pypostx.nzb import contains_password_meta, strip_password_meta
from pypostx.processes import run_process
from pypostx.rar import assert_password_not_in_argv, build_rar_command, password_stdin
from pypostx.settings import NewznabTarget, Settings
from pypostx.utils import (
    assert_tree_without_symlinks,
    is_loopback_host,
    is_private_host,
    safe_rmtree,
    safe_unlink,
    scrub_secrets,
    validate_archive_name,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "newznab"
SECRET = "Sup3rS3cr3t-Pass#99"


def _conf_lines(*extra: str) -> str:
    base = [
        "monitor_dir = /tmp/mon",
        "output_dir = /tmp/nzb",
        "groups = alt.binaries.test",
        "[server]",
        "host = news.example.com",
        "user = u1",
        "pass = secret",
        "connection = 4",
        "enabled = true",
    ]
    return "\n".join([*base, *extra])


def _target(**kw: object) -> NewznabTarget:
    base: dict[str, object] = {
        "name": "t",
        "enabled": True,
        "url": "https://indexer.example.com",
        "apikey": "KEY",
        "path": "/api/v2/nzbadd",
        "timeout_sec": 5.0,
    }
    base.update(kw)
    return NewznabTarget(**base)  # type: ignore[arg-type]


# --------------------------------------------------------------------------
# F1 — secrets must never reach process arguments
# --------------------------------------------------------------------------


def test_f1_rar_argv_has_no_password() -> None:
    cmd = build_rar_command(
        rar_path=Path("/usr/bin/rar"),
        archive_path=Path("/tmp/x/a.rar"),
        source=Path("/tmp/f.bin"),
        password=SECRET,
    )
    assert "-hp" in cmd
    assert all(SECRET not in arg for arg in cmd)
    assert "-cfg-" in cmd


def test_f1_guard_rejects_password_in_argv() -> None:
    with pytest.raises(Exception, match="process arguments"):
        assert_password_not_in_argv(["/usr/bin/rar", "a", f"-hp{SECRET}"], SECRET)


def test_f1_password_reaches_stdin_not_cmdline(tmp_path: Path) -> None:
    """A child sees the secret on stdin while /proc/<pid>/cmdline stays clean."""
    probe = tmp_path / "probe.sh"
    probe.write_text(
        "#!/bin/sh\n"
        'printf "ARGV:%s\\n" "$(tr "\\0" " " < /proc/$$/cmdline)"\n'
        'printf "STDIN:%s\\n" "$(cat)"\n',
        encoding="ascii",
    )
    probe.chmod(0o700)
    rc, out = run_process([str(probe), "-hp"], stdin_data=password_stdin(SECRET))
    assert rc == 0
    argv_line = next(line for line in out.splitlines() if line.startswith("ARGV:"))
    stdin_line = next(line for line in out.splitlines() if line.startswith("STDIN:"))
    assert SECRET not in argv_line
    assert SECRET in stdin_line


def test_f1_child_without_stdin_data_cannot_read_parent_stdin(tmp_path: Path) -> None:
    probe = tmp_path / "readin.sh"
    probe.write_text("#!/bin/sh\ncat; echo END\n", encoding="ascii")
    probe.chmod(0o700)
    rc, out = run_process([str(probe)])
    assert rc == 0
    assert out.strip() == "END"


@pytest.mark.skipif(shutil.which("rar") is None, reason="rar binary not installed")
def test_f1_stdin_password_still_encrypts_archive(tmp_path: Path) -> None:
    """Moving the password off argv must not silently drop the encryption."""
    from pypostx.rar import create_encrypted_rar, list_rar_members

    src = tmp_path / "payload.bin"
    src.write_bytes(b"x" * 2048)
    ws = tmp_path / "ws"
    ws.mkdir()
    settings = Settings(work_dir=tmp_path, rar_path=Path(shutil.which("rar")), rar_size=0)
    rar_set = create_encrypted_rar(
        settings=settings,
        workspace=ws,
        archive_name="arch",
        source=src,
        password=SECRET,
    )
    # Headers are encrypted: listing without the password must fail.
    proc = subprocess.run(
        [str(settings.rar_path), "l", "-cfg-", str(rar_set.primary)],
        capture_output=True,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode != 0
    members = list_rar_members(settings.rar_path, rar_set.primary, SECRET)
    assert members == ["payload.bin"]


@pytest.mark.skipif(shutil.which("rar") is None, reason="rar binary not installed")
def test_f1_member_listing_has_no_password_prompt(tmp_path: Path) -> None:
    """rar writes its prompt to stderr; it must not become a fake member."""
    from pypostx.rar import create_encrypted_rar, list_rar_members

    src = tmp_path / "rel"
    src.mkdir()
    (src / "a.bin").write_bytes(b"a" * 512)
    ws = tmp_path / "ws"
    ws.mkdir()
    settings = Settings(work_dir=tmp_path, rar_path=Path(shutil.which("rar")), rar_size=0)
    rar_set = create_encrypted_rar(
        settings=settings,
        workspace=ws,
        archive_name="arch",
        source=src,
        password=SECRET,
    )
    members = list_rar_members(settings.rar_path, rar_set.primary, SECRET)
    assert members == ["a.bin"]
    assert not any("password" in m.lower() for m in members)


# --------------------------------------------------------------------------
# F2 — no implicit transport downgrade
# --------------------------------------------------------------------------


def test_f2_missing_scheme_is_rejected() -> None:
    with pytest.raises(ValueError, match="no scheme"):
        normalize_indexer_url("indexer.example.com")
    with pytest.raises(ValueError, match="no scheme"):
        normalize_indexer_url("//indexer.example.com")


def test_f2_plaintext_needs_explicit_optin() -> None:
    with pytest.raises(NewznabError, match="plaintext"):
        assert_transport_allowed(_target(url="http://indexer.example.com"))
    assert_transport_allowed(
        _target(url="http://indexer.example.com", allow_plaintext=True)
    )


def test_f2_loopback_plaintext_is_allowed_without_optin() -> None:
    assert_transport_allowed(_target(url="http://127.0.0.1:8080"))
    assert_transport_allowed(_target(url="http://localhost:8080"))
    # A private LAN address still needs the opt-in: it leaves the machine.
    with pytest.raises(NewznabError, match="plaintext"):
        assert_transport_allowed(_target(url="http://192.168.1.5"))


def test_f2_settings_reject_plaintext_target(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="plaintext"):
        Settings(
            work_dir=tmp_path,
            newznab_enabled=True,
            newznab_targets=(_target(name="a", url="http://indexer.example.com"),),
        )


def test_f2_conf_rejects_schemeless_url(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(
        _conf_lines("[newznab]", "enabled = true", "url = 10.0.0.5", "apikey = K"),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="no scheme"):
        parse_conf_file(conf)


# --------------------------------------------------------------------------
# F3 — archive password must not leak to indexers
# --------------------------------------------------------------------------


NZB_WITH_PASSWORD = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<nzb xmlns="http://www.newzbin.com/DTD/2003/nzb">\n'
    "  <head>\n"
    f'    <meta type="password">{SECRET}</meta>\n'
    "  </head>\n"
    '  <file poster="x" date="1" subject="s">\n'
    "    <segments>\n"
    '      <segment bytes="1" number="1">mid@PyPostX</segment>\n'
    "    </segments>\n"
    "  </file>\n"
    "</nzb>\n"
).encode("utf-8")


def test_f3_strip_password_meta_removes_secret_and_empty_head() -> None:
    cleaned = strip_password_meta(NZB_WITH_PASSWORD)
    assert SECRET.encode() not in cleaned
    assert b"<head>" not in cleaned
    assert b"<segment" in cleaned
    assert not contains_password_meta(cleaned)


@pytest.mark.parametrize(
    "meta",
    [
        b"<meta type='password'>S3CR3T</meta>",
        b'<META TYPE="password">S3CR3T</META>',
        b'<meta   type = "password" >S3CR3T</meta>',
    ],
)
def test_f3_strip_handles_quote_case_and_space_variants(meta: bytes) -> None:
    doc = b"<nzb><head>\n  " + meta + b"\n</head></nzb>"
    assert b"S3CR3T" not in strip_password_meta(doc)


def test_f3_upload_strips_password_by_default(tmp_path: Path, nzbadd_server) -> None:
    nzb = tmp_path / "rel.nzb"
    nzb.write_bytes(NZB_WITH_PASSWORD)
    url, state = nzbadd_server
    post_nzbadd(target=_target(url=url, allow_plaintext=True), nzb_path=nzb)
    assert SECRET.encode() not in state["body"]
    assert b"mid@PyPostX" in state["body"]


def test_f3_upload_keeps_password_only_with_explicit_optin(
    tmp_path: Path, nzbadd_server
) -> None:
    nzb = tmp_path / "rel.nzb"
    nzb.write_bytes(NZB_WITH_PASSWORD)
    url, state = nzbadd_server
    post_nzbadd(
        target=_target(url=url, allow_plaintext=True, upload_password_meta=True),
        nzb_path=nzb,
    )
    assert SECRET.encode() in state["body"]


def test_f3_on_disk_nzb_is_untouched(tmp_path: Path, nzbadd_server) -> None:
    """Stripping happens in memory — the local NZB keeps the password."""
    nzb = tmp_path / "rel.nzb"
    nzb.write_bytes(NZB_WITH_PASSWORD)
    url, _state = nzbadd_server
    post_nzbadd(target=_target(url=url, allow_plaintext=True), nzb_path=nzb)
    assert nzb.read_bytes() == NZB_WITH_PASSWORD


# --------------------------------------------------------------------------
# F4 / F5 — TLS and NNTP transport
# --------------------------------------------------------------------------


def test_f4_ssl_verify_off_refused_for_public_host() -> None:
    with pytest.raises(NewznabError, match="public host"):
        assert_transport_allowed(
            _target(url="https://indexer.example.com", ssl_verify=False)
        )


def test_f4_ssl_verify_off_allowed_for_private_host() -> None:
    assert_transport_allowed(_target(url="https://192.168.1.5", ssl_verify=False))
    assert_transport_allowed(_target(url="https://127.0.0.1", ssl_verify=False))


def test_f4_host_classification_does_not_trust_names() -> None:
    assert is_private_host("10.0.0.1")
    assert is_private_host("192.168.0.10")
    assert is_loopback_host("127.0.0.1")
    assert is_loopback_host("::1")
    # Attacker-chosen names must not pass as private, however they look.
    assert not is_private_host("127.0.0.1.evil.com")
    assert not is_private_host("internal.corp")
    assert not is_loopback_host("localhost.evil.com")


def test_f4_settings_reject_insecure_tls_for_public_target(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="ssl_verify"):
        Settings(
            work_dir=tmp_path,
            newznab_enabled=True,
            newznab_targets=(
                _target(name="a", url="https://indexer.example.com", ssl_verify=False),
            ),
        )


def test_f5_plaintext_nntp_requires_optin(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="nntp_allow_plaintext"):
        Settings(work_dir=tmp_path, nntp_ssl=False)
    Settings(work_dir=tmp_path, nntp_ssl=False, nntp_allow_plaintext=True)


def test_f5_connection_pool_refuses_plaintext_without_optin(tmp_path: Path) -> None:
    from pypostx.connections import ConnectionPool
    from pypostx.nntp import NntpError

    settings = Settings(work_dir=tmp_path, nntp_ssl=False, nntp_allow_plaintext=True)
    unsafe = object.__new__(Settings)
    object.__setattr__(unsafe, "__dict__", dict(settings.__dict__))
    object.__setattr__(unsafe, "nntp_allow_plaintext", False)
    with pytest.raises(NntpError, match="plaintext"):
        ConnectionPool(unsafe)  # type: ignore[arg-type]


def test_f5_default_nntp_context_is_strict() -> None:
    from pypostx.connections import _default_nntp_context

    ctx = _default_nntp_context()
    assert ctx.check_hostname is True
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.minimum_version >= ssl.TLSVersion.TLSv1_2


# --------------------------------------------------------------------------
# F6 — secret scrubbing
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "apikey=aabbccddeeff001122334455",
        "api_key: aabbccddeeff001122334455",
        "api_token = aabbccddeeff001122334455",
        'json {"apikey": "aabbccddeeff001122334455"}',
        "Authorization: Bearer aabbccddeeff001122334455",
        "pass=aabbccddeeff001122334455&cat=5000",
        "PASSWORD:aabbccddeeff001122334455",
        "'secret' = 'aabbccddeeff001122334455'",
        "-hpaabbccddeeff001122334455",
        "AUTHINFO PASS aabbccddeeff001122334455",
    ],
)
def test_f6_patterns_redact_common_shapes(text: str) -> None:
    assert "aabbccddeeff001122334455" not in scrub_secrets(text)


@pytest.mark.parametrize(
    "secret",
    [
        "plain-secret",
        "with space",
        "with#hash",
        "with=equals:and:colons",
        "ümläut-pässwörd",
        "a" * 300,
        "sym!@$%^&*()_+{}[]",
        '"quoted"',
    ],
)
def test_f6_known_secret_redacted_in_every_encoding(secret: str) -> None:
    import html
    from urllib.parse import quote, quote_plus

    for rendering in (
        f"value={secret}",
        f"url=https://x/?k={quote(secret, safe='')}",
        f"form={quote_plus(secret)}",
        json.dumps({"k": secret}),
        f"<meta>{html.escape(secret)}</meta>",
        repr({"k": secret}),
    ):
        cleaned = scrub_secrets(rendering, [secret])
        assert secret not in cleaned
        assert html.escape(secret) not in cleaned or "[REDACTED]" in cleaned


def test_f6_empty_secret_does_not_blank_everything() -> None:
    assert scrub_secrets("harmless text", ["", None]) == "harmless text"  # type: ignore[list-item]


def test_f6_logging_filter_redacts_registered_secret() -> None:
    import logging

    from pypostx.logging_setup import (
        SecretFilter,
        clear_runtime_secrets_for_tests,
        register_secret,
    )

    clear_runtime_secrets_for_tests()
    register_secret(SECRET)
    try:
        flt = SecretFilter()
        record = logging.LogRecord(
            "pypostx", logging.ERROR, __file__, 1, "boom %s", (SECRET,), None
        )
        flt.filter(record)
        assert SECRET not in str(record.msg)
    finally:
        clear_runtime_secrets_for_tests()


# --------------------------------------------------------------------------
# F7 — config file permissions
# --------------------------------------------------------------------------


def test_f7_world_readable_conf_is_refused(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(_conf_lines(), encoding="utf-8")
    conf.chmod(0o644)
    with pytest.raises(ValueError, match="accessible to other users"):
        assert_conf_file_secure(conf)
    with pytest.raises(ValueError, match="accessible to other users"):
        load_settings(conf)


def test_f7_group_writable_conf_is_refused(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(_conf_lines(), encoding="utf-8")
    conf.chmod(0o660)
    with pytest.raises(ValueError, match="accessible to other users"):
        assert_conf_file_secure(conf)


def test_f7_symlinked_conf_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real.conf"
    real.write_text(_conf_lines(), encoding="utf-8")
    real.chmod(0o600)
    link = tmp_path / "PyPostX.conf"
    link.symlink_to(real)
    with pytest.raises(ValueError, match="symlink"):
        assert_conf_file_secure(link)


def test_f7_private_conf_is_accepted(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(_conf_lines(), encoding="utf-8")
    conf.chmod(0o600)
    assert_conf_file_secure(conf)
    settings = load_settings(conf)
    assert settings.nntp_host == "news.example.com"
    assert stat.S_IMODE(conf.stat().st_mode) == 0o600


# --------------------------------------------------------------------------
# F8 — startup errors must not echo values
# --------------------------------------------------------------------------


def test_f8_bad_value_error_hides_the_value(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(_conf_lines("threads = Sup3rS3cr3tValue"), encoding="utf-8")
    with pytest.raises(ValueError) as err:
        parse_conf_file(conf)
    message = str(err.value)
    assert "Sup3rS3cr3tValue" not in message
    assert "threads" in message


def test_f8_main_scrubs_startup_errors(tmp_path: Path, capsys) -> None:
    from pypostx.main import main

    conf = tmp_path / "PyPostX.conf"
    conf.write_text(_conf_lines("nntp_port = notanumber"), encoding="utf-8")
    conf.chmod(0o600)
    rc = main(["--conf", str(conf)])
    captured = capsys.readouterr()
    assert rc == 2
    assert "notanumber" not in captured.err + captured.out


# --------------------------------------------------------------------------
# Config parser robustness
# --------------------------------------------------------------------------


def test_parser_keeps_hash_inside_password(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(
        "\n".join(
            [
                "monitor_dir = /tmp/mon",
                "output_dir = /tmp/nzb",
                "groups = alt.binaries.test",
                "[server]",
                "host = news.example.com",
                "user = u1",
                "pass = abc#def#ghi",
                "connection = 4",
                "enabled = true",
            ]
        ),
        encoding="utf-8",
    )
    assert parse_conf_file(conf)["nntp_pass"] == "abc#def#ghi"


def test_parser_still_strips_real_inline_comment(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(_conf_lines("threads = 7   # worker threads"), encoding="utf-8")
    assert parse_conf_file(conf)["threads"] == 7


def test_parser_keeps_quoted_value_with_hash(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(
        "\n".join(
            [
                "monitor_dir = /tmp/mon",
                "output_dir = /tmp/nzb",
                "groups = alt.binaries.test",
                "[server]",
                "host = news.example.com",
                "user = u1",
                'pass = "a b # c"',
                "connection = 4",
                "enabled = true",
            ]
        ),
        encoding="utf-8",
    )
    assert parse_conf_file(conf)["nntp_pass"] == "a b # c"


def test_parser_rejects_duplicate_keys(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(_conf_lines("threads = 3", "threads = 9"), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate setting"):
        parse_conf_file(conf)


def test_parser_rejects_duplicate_key_inside_server_block(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(
        "\n".join(
            [
                "monitor_dir = /tmp/mon",
                "output_dir = /tmp/nzb",
                "groups = alt.binaries.test",
                "[server]",
                "host = news.example.com",
                "user = u1",
                "pass = secret",
                "ssl = true",
                "ssl = false",
                "connection = 4",
                "enabled = true",
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate setting"):
        parse_conf_file(conf)


def test_parser_rejects_locked_security_key(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(_conf_lines("gen_pass = false"), encoding="utf-8")
    with pytest.raises(ValueError, match="locked"):
        parse_conf_file(conf)


# --------------------------------------------------------------------------
# Filesystem guards
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["..", ".", "../escape", "a/b", "a\\b", "", "with space", "x" * 201, "\u202ename"],
)
def test_archive_name_rejects_traversal_shapes(name: str) -> None:
    with pytest.raises(ValueError):
        validate_archive_name(name)


def test_safe_unlink_refuses_symlink_and_escape(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    box = tmp_path / "box"
    box.mkdir()
    link = box / "link.txt"
    link.symlink_to(outside)
    with pytest.raises(OSError, match="symlink"):
        safe_unlink(link, expected_parent=box)
    assert outside.exists()
    with pytest.raises(OSError, match="escapes"):
        safe_unlink(outside, expected_parent=box)
    assert outside.exists()


def test_safe_rmtree_refuses_escape_via_symlinked_child(tmp_path: Path) -> None:
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("keep", encoding="utf-8")
    box = tmp_path / "box"
    box.mkdir()
    link = box / "ws"
    link.symlink_to(victim, target_is_directory=True)
    with pytest.raises(OSError, match="symlink"):
        safe_rmtree(link, expected_parent=box)
    assert (victim / "keep.txt").exists()


def test_workspace_path_for_rejects_traversal(tmp_path: Path) -> None:
    from pypostx.database import Database
    from pypostx.workspace import WorkspaceManager

    db = Database(tmp_path / "db.sqlite3")
    try:
        ws = WorkspaceManager(tmp_path / "tmp", db)
        with pytest.raises(ValueError):
            ws.path_for("../../etc")
        with pytest.raises(ValueError):
            ws.path_for("/etc/passwd")
    finally:
        db.close()


def test_history_csv_injection_is_neutralized(tmp_path: Path) -> None:
    writer = HistoryWriter(tmp_path / "history.csv")
    job = Job(
        job_id="j1",
        source_path="=cmd|' /C calc'!A0",
        source_size=1,
        source_mtime=0.0,
        source_hash=None,
        archive_name="@SUM(1+1)",
        archive_password="pw",
        workspace="",
        state=JobState.COMPLETED,
        created_at="now",
        updated_at="now",
    )
    writer.append(job)
    body = (tmp_path / "history.csv").read_text(encoding="utf-8")
    for line in body.splitlines()[1:]:
        for cell in line.split(","):
            assert not cell.lstrip('"').startswith(("=", "+", "@"))
    assert stat.S_IMODE((tmp_path / "history.csv").stat().st_mode) == 0o600


# --------------------------------------------------------------------------
# HTTP client hardening: redirects, proxies, oversized bodies, isolation
# --------------------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    mode = "ok"
    state: dict = {}

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        cls = type(self)
        cls.state["body"] = body
        cls.state["hits"] = cls.state.get("hits", 0) + 1
        cls.state["path"] = self.path
        if cls.mode == "redirect":
            self.send_response(302)
            self.send_header("Location", cls.state["redirect_to"])
            self.end_headers()
            return
        if cls.mode == "huge":
            payload = b"x" * (2 * 1024 * 1024)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        payload = json.dumps({"success": True, "status": "staged"}).encode()
        self.send_response(201)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt: str, *args: object) -> None:
        return


def _serve(handler_cls: type[BaseHTTPRequestHandler]) -> tuple[str, HTTPServer]:
    server = HTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}", server


@pytest.fixture()
def nzbadd_server():
    class H(_Handler):
        mode = "ok"
        state: dict = {}

    url, server = _serve(H)
    try:
        yield url, H.state
    finally:
        server.shutdown()


def test_http_redirect_is_refused_and_credentials_not_replayed(tmp_path: Path) -> None:
    class Victim(_Handler):
        mode = "ok"
        state: dict = {}

    class Redirector(_Handler):
        mode = "redirect"
        state: dict = {}

    victim_url, victim_server = _serve(Victim)
    redirect_url, redirect_server = _serve(Redirector)
    Redirector.state["redirect_to"] = victim_url + "/api/v2/nzbadd"
    try:
        with pytest.raises(NewznabError, match="redirect"):
            post_nzbadd(
                target=_target(url=redirect_url, apikey="KEY-A", allow_plaintext=True),
                nzb_path=FIXTURES / "sample.nzb",
            )
        assert Victim.state.get("hits") is None
    finally:
        redirect_server.shutdown()
        victim_server.shutdown()


def test_oversized_indexer_response_is_rejected() -> None:
    class Huge(_Handler):
        mode = "huge"
        state: dict = {}

    url, server = _serve(Huge)
    try:
        with pytest.raises(NewznabError, match="exceeds"):
            post_nzbadd(
                target=_target(url=url, allow_plaintext=True),
                nzb_path=FIXTURES / "sample.nzb",
            )
    finally:
        server.shutdown()


def test_env_proxy_is_ignored(monkeypatch, nzbadd_server) -> None:
    """http_proxy in the environment must not divert credentials."""
    url, state = nzbadd_server
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    result = post_nzbadd(
        target=_target(url=url, allow_plaintext=True),
        nzb_path=FIXTURES / "sample.nzb",
    )
    assert result.success
    assert state["hits"] == 1


def test_multi_target_failure_does_not_leak_other_key(tmp_path: Path) -> None:
    """A failing target must not expose the api key of a different target."""

    class Fail(_Handler):
        mode = "huge"
        state: dict = {}

    bad_url, bad_server = _serve(Fail)
    try:
        settings = Settings(
            work_dir=tmp_path,
            newznab_enabled=True,
            newznab_targets=(
                _target(name="bad", url=bad_url, apikey="KEY-BAD", allow_plaintext=True),
                _target(
                    name="other",
                    url="https://other.example.com",
                    apikey="KEY-OTHER",
                    enabled=False,
                ),
            ),
        )
        with pytest.raises(NewznabError) as err:
            upload_after_usenet(settings=settings, nzb_path=FIXTURES / "sample.nzb")
        message = str(err.value)
        assert "KEY-BAD" not in message
        assert "KEY-OTHER" not in message
    finally:
        bad_server.shutdown()


def test_api_key_is_not_placed_in_url() -> None:
    target = _target(url="https://indexer.example.com", apikey="KEY-IN-URL")
    assert "KEY-IN-URL" not in build_nzbadd_url(target)


def test_disabled_target_is_never_uploaded_to(tmp_path: Path, nzbadd_server) -> None:
    url, state = nzbadd_server
    settings = Settings(
        work_dir=tmp_path,
        newznab_enabled=True,
        newznab_targets=(
            _target(name="on", url=url, allow_plaintext=True),
            _target(name="off", url=url, allow_plaintext=True, enabled=False),
        ),
    )
    results = upload_after_usenet(settings=settings, nzb_path=FIXTURES / "sample.nzb")
    assert [r.target_name for r in results] == ["on"]
    assert state["hits"] == 1


def test_master_switch_off_blocks_all_uploads(tmp_path: Path, nzbadd_server) -> None:
    url, state = nzbadd_server
    settings = Settings(
        work_dir=tmp_path,
        newznab_enabled=False,
        newznab_targets=(_target(name="on", url=url, allow_plaintext=True),),
    )
    assert upload_after_usenet(settings=settings, nzb_path=FIXTURES / "sample.nzb") == []
    assert state.get("hits") is None


def test_nzb_symlink_is_not_uploaded(tmp_path: Path, nzbadd_server) -> None:
    url, _state = nzbadd_server
    real = tmp_path / "real.nzb"
    real.write_bytes(NZB_WITH_PASSWORD)
    link = tmp_path / "link.nzb"
    link.symlink_to(real)
    with pytest.raises(NewznabError, match="symlink"):
        post_nzbadd(target=_target(url=url, allow_plaintext=True), nzb_path=link)


def test_nfo_symlink_is_skipped(tmp_path: Path, nzbadd_server) -> None:
    url, state = nzbadd_server
    secret_file = tmp_path / "id_rsa"
    secret_file.write_text("PRIVATE KEY MATERIAL", encoding="utf-8")
    nzb = tmp_path / "rel.nzb"
    nzb.write_bytes(NZB_WITH_PASSWORD)
    nfo_link = tmp_path / "rel.nfo"
    nfo_link.symlink_to(secret_file)
    post_nzbadd(
        target=_target(url=url, allow_plaintext=True, upload_nfo=True),
        nzb_path=nzb,
        nfo_path=nfo_link,
    )
    assert b"PRIVATE KEY MATERIAL" not in state["body"]


def test_multipart_filename_cannot_break_out_of_header(tmp_path: Path, nzbadd_server) -> None:
    url, state = nzbadd_server
    nasty = tmp_path / 'a"b\nc.nzb'
    nasty.write_bytes(NZB_WITH_PASSWORD)
    post_nzbadd(target=_target(url=url, allow_plaintext=True), nzb_path=nasty)
    disposition = [
        line
        for line in state["body"].split(b"\r\n")
        if line.startswith(b"Content-Disposition") and b'name="nzb"' in line
    ]
    assert len(disposition) == 1
    assert b'filename="a_bc.nzb"' in disposition[0]
    # No raw quote or newline may appear inside the filename parameter.
    for line in state["body"].split(b"\r\n"):
        if line.startswith(b"Content-Disposition") and b"filename=" in line:
            value = line.split(b'filename="', 1)[1]
            assert value.count(b'"') == 1


def test_nfo_over_size_limit_is_skipped(tmp_path: Path, nzbadd_server) -> None:
    url, state = nzbadd_server
    nzb = tmp_path / "rel.nzb"
    nzb.write_bytes(NZB_WITH_PASSWORD)
    nfo = tmp_path / "rel.nfo"
    nfo.write_bytes(b"N" * 70000)
    post_nzbadd(
        target=_target(url=url, allow_plaintext=True, upload_nfo=True),
        nzb_path=nzb,
        nfo_path=nfo,
    )
    assert b'name="nfo"' not in state["body"]


def test_subprocess_runner_never_uses_a_shell(tmp_path: Path) -> None:
    """Argument values must not be interpreted by a shell."""
    marker = tmp_path / "pwned.txt"
    probe = tmp_path / "echo.sh"
    probe.write_text("#!/bin/sh\nprintf '%s' \"$1\"\n", encoding="ascii")
    probe.chmod(0o700)
    rc, out = run_process([str(probe), f"; touch {marker}"])
    assert rc == 0
    assert out.strip() == f"; touch {marker}"
    assert not marker.exists()


# --------------------------------------------------------------------------
# Adversarial round: symlink exfiltration (found while attacking the fixes)
# --------------------------------------------------------------------------


def _release_with_symlink(tmp_path: Path) -> tuple[Path, Path]:
    """A release folder holding a symlink to a secret outside of it."""
    secret = tmp_path / "id_rsa"
    secret.write_text("SENSITIVE-KEY-MATERIAL\n", encoding="ascii")
    release = tmp_path / "Some.Release"
    release.mkdir()
    (release / "real.bin").write_bytes(b"payload")
    (release / "innocent.txt").symlink_to(secret)
    return release, secret


def test_symlink_in_release_is_rejected_before_packing(tmp_path: Path) -> None:
    """rar dereferences links, so a planted link must stop the job."""
    release, _ = _release_with_symlink(tmp_path)
    with pytest.raises(OSError, match="symlink"):
        assert_tree_without_symlinks(release, what="RAR source")


def test_plain_release_passes_the_symlink_guard(tmp_path: Path) -> None:
    release = tmp_path / "Clean.Release"
    (release / "sub").mkdir(parents=True)
    (release / "sub" / "a.bin").write_bytes(b"x")
    hardlink = release / "b.bin"
    os.link(release / "sub" / "a.bin", hardlink)
    assert_tree_without_symlinks(release)  # must not raise
    assert hardlink.exists()


@pytest.mark.skipif(shutil.which("rar") is None, reason="rar binary not installed")
def test_rar_refuses_source_tree_with_symlink(tmp_path: Path) -> None:
    """End-to-end: no archive is produced and the secret stays unread."""
    from pypostx.rar import RarError, create_encrypted_rar

    release, _ = _release_with_symlink(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    settings = Settings(rar_path=Path(shutil.which("rar") or "/usr/bin/rar"))
    with pytest.raises(RarError, match="symlink"):
        create_encrypted_rar(
            settings=settings,
            workspace=workspace,
            archive_name="rel01",
            source=release,
            password=SECRET,
        )
    assert list(workspace.glob("*.rar")) == []


def test_staging_never_dereferences_a_symlink(tmp_path: Path) -> None:
    """compress=false path: copytree must not turn a link into its target."""
    from pypostx.database import Database
    from pypostx.workspace import WorkspaceError, WorkspaceManager

    release, _ = _release_with_symlink(tmp_path)
    db = Database(tmp_path / "state.db")
    manager = WorkspaceManager(tmp_path / "tmp", db)
    with pytest.raises(WorkspaceError, match="symlink"):
        manager.stage_source("rel01", release)
    staged = tmp_path / "tmp" / "rel01" / release.name / "innocent.txt"
    assert not staged.exists()
    for path in (tmp_path / "tmp").rglob("*"):
        if path.is_file() and not path.is_symlink():
            assert b"SENSITIVE-KEY-MATERIAL" not in path.read_bytes()


# --------------------------------------------------------------------------
# Adversarial round: password meta variants and secret shapes
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        b'<meta type="password">S3CR3T</meta>',
        b'<meta  value="S3CR3T"  type="password"/>',
        b"<meta value='S3CR3T' type='password' />",
        b"<meta type=password>S3CR3T</meta>",
        b'<meta TYPE="PASSWORD">S3CR3T</meta>',
    ],
)
def test_password_meta_is_stripped_in_any_attribute_order(raw: bytes) -> None:
    stripped = strip_password_meta(raw)
    assert b"S3CR3T" not in stripped
    assert not contains_password_meta(stripped)


def test_stripping_keeps_other_meta_elements() -> None:
    raw = b'<head><meta type="password">S3CR3T</meta><meta type="tag">Movies</meta></head>'
    stripped = strip_password_meta(raw)
    assert b"S3CR3T" not in stripped
    assert b'<meta type="tag">Movies</meta>' in stripped


def test_upload_refuses_when_password_meta_survives(tmp_path: Path, monkeypatch, nzbadd_server) -> None:
    """Fail closed: a stripper that misses something must block the upload."""
    import pypostx.newznab as newznab_mod

    url, state = nzbadd_server
    nzb = tmp_path / "rel.nzb"
    nzb.write_bytes(NZB_WITH_PASSWORD)
    monkeypatch.setattr(newznab_mod, "strip_password_meta", lambda data: data)
    with pytest.raises(NewznabError, match="password meta"):
        post_nzbadd(target=_target(url=url, allow_plaintext=True), nzb_path=nzb)
    assert "body" not in state


@pytest.mark.parametrize(
    "line",
    [
        "<password>Sup3rSecret</password>",
        "creds=[Sup3rSecret]",
        '<meta type="password">Sup3rSecret</meta>',
        "Authorization: Bearer Sup3rSecret",
    ],
)
def test_scrubbing_covers_xml_and_bracket_shapes(line: str) -> None:
    assert "Sup3rSecret" not in scrub_secrets(line)


def test_scrubbing_is_idempotent() -> None:
    once = scrub_secrets("apikey=Sup3rSecret")
    assert scrub_secrets(once) == once


# --------------------------------------------------------------------------
# Adversarial round: credential-bearing URLs must not be logged
# --------------------------------------------------------------------------


def test_logged_url_drops_userinfo_and_query() -> None:
    from pypostx.newznab import safe_display_url

    shown = safe_display_url("https://admin:Sup3rSecret@indexer.example.com:8443/api?apikey=KEY")
    assert shown == "https://indexer.example.com:8443"
    assert "Sup3rSecret" not in shown
    assert "KEY" not in shown


def test_upload_after_usenet_does_not_log_credentials(tmp_path: Path, caplog, nzbadd_server) -> None:
    import logging

    url, _ = nzbadd_server
    nzb = tmp_path / "rel.nzb"
    nzb.write_bytes(NZB_WITH_PASSWORD)
    target = _target(url=url, allow_plaintext=True, apikey="Sup3rSecret")
    with caplog.at_level(logging.DEBUG, logger="pypostx.newznab"):
        upload_after_usenet(
            settings=Settings(newznab_enabled=True, newznab_targets=(target,)),
            nzb_path=nzb,
        )
    assert "Sup3rSecret" not in caplog.text


# --------------------------------------------------------------------------
# Adversarial round: NNTP header / command injection
# --------------------------------------------------------------------------


def _plan(file_name: str = "clean.bin"):
    from pypostx.jobs import ArticlePlan

    return ArticlePlan(
        job_id="j1",
        article_index=0,
        file_name=file_name,
        file_index=0,
        file_count=1,
        part=1,
        part_total=1,
        offset=0,
        size=32,
    )


def test_poster_with_crlf_cannot_add_headers(tmp_path: Path) -> None:
    from pypostx.article import build_article

    payload = tmp_path / "clean.bin"
    payload.write_bytes(b"A" * 32)
    with pytest.raises(ValueError, match="From header contains a control character"):
        build_article(
            plan=_plan(),
            file_path=payload,
            settings=Settings(obfuscate=False),
            job_poster="Me <m@e.com>\r\nControl: cancel <victim@news>",
        )


def test_clean_poster_still_builds_an_article(tmp_path: Path) -> None:
    from pypostx.article import build_article

    payload = tmp_path / "clean.bin"
    payload.write_bytes(b"A" * 32)
    art = build_article(
        plan=_plan(),
        file_path=payload,
        settings=Settings(obfuscate=False),
        job_poster="Me <m@e.com>",
    )
    assert art.headers.count(b"\r\n") == 5  # 4 headers + terminating blank line
    assert b"Control:" not in art.headers


@pytest.mark.parametrize(
    "group",
    ["alt.binaries.test\r\nControl: cancel <x@y>", "alt.binaries\nX: 1", "alt.b\x00in", " "],
)
def test_newsgroup_with_control_characters_is_rejected(group: str) -> None:
    with pytest.raises(ValueError, match="invalid newsgroup name"):
        Settings(groups=(group,))


def test_nntp_command_with_newline_is_refused() -> None:
    """Credentials carrying CRLF must not smuggle a second command."""
    from pypostx.nntp import NntpConnection, NntpError

    conn = NntpConnection.__new__(NntpConnection)
    sent: list[bytes] = []

    class _Sock:
        def sendall(self, data: bytes) -> None:
            sent.append(data)

    conn._sock = _Sock()  # type: ignore[attr-defined]
    conn.conn_id = 1  # type: ignore[attr-defined]
    with pytest.raises(NntpError, match="embedded newline"):
        conn._send_line("AUTHINFO PASS Sup3rSecret\r\nQUIT")
    assert sent == []
    conn._send_line("MODE READER")
    assert sent == [b"MODE READER\r\n"]


def test_nntp_injection_error_does_not_echo_the_password() -> None:
    from pypostx.nntp import NntpConnection, NntpError

    conn = NntpConnection.__new__(NntpConnection)
    conn._sock = object()  # type: ignore[attr-defined]
    conn.conn_id = 1  # type: ignore[attr-defined]
    with pytest.raises(NntpError) as excinfo:
        conn._send_line("AUTHINFO PASS Sup3rSecret\r\nQUIT")
    assert "Sup3rSecret" not in str(excinfo.value)


@pytest.mark.skipif(shutil.which("rar") is None, reason="rar binary not installed")
def test_rar_stores_links_as_links_even_if_one_slips_through(tmp_path: Path) -> None:
    """Second layer for the TOCTOU window between the check and the packing."""
    from pypostx.rar import password_stdin

    secret = tmp_path / "secret.txt"
    secret.write_text("SENSITIVE-KEY-MATERIAL\n", encoding="ascii")
    release = tmp_path / "rel"
    release.mkdir()
    (release / "real.bin").write_bytes(b"payload")
    (release / "innocent.txt").symlink_to(secret)
    cmd = build_rar_command(
        rar_path=Path(shutil.which("rar") or "/usr/bin/rar"),
        archive_path=tmp_path / "a.rar",
        source=release,
        password=SECRET,
    )
    assert "-ol" in cmd
    rc, _out = run_process(cmd, stdin_data=password_stdin(SECRET))
    assert rc == 0
    def _print(member: str) -> bytes:
        proc = subprocess.run(
            [
                shutil.which("rar") or "/usr/bin/rar",
                "p",
                "-inul",
                "-hp",
                "-cfg-",
                str(tmp_path / "a.rar"),
                member,
            ],
            input=password_stdin(SECRET) or b"",
            capture_output=True,
            timeout=60,
            check=False,
        )
        return proc.stdout

    # Control: regular members are readable, so an empty result below really
    # means "the link target was not packed".
    assert _print("real.bin") == b"payload"
    assert b"SENSITIVE-KEY-MATERIAL" not in _print("innocent.txt")


# --------------------------------------------------------------------------
# Adversarial round: subprocess output must not be silently truncated
# --------------------------------------------------------------------------


def test_process_output_is_complete_under_load(tmp_path: Path) -> None:
    """RAR member listings are parsed from this output, so losing it is unsafe.

    The runner used to stop reading as soon as the child had exited, which
    dropped output still buffered in the pipe — the archive then looked empty
    to the verification step.
    """
    import concurrent.futures

    probe = tmp_path / "many.sh"
    probe.write_text(
        "#!/bin/sh\ni=0\nwhile [ $i -lt 200 ]; do echo line$i; i=$((i+1)); done\n",
        encoding="ascii",
    )
    probe.chmod(0o700)

    def once(_: int) -> tuple[int, int]:
        rc, out = run_process([str(probe)])
        return rc, len(out.splitlines())

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(once, range(48)))
    assert all(rc == 0 for rc, _ in results)
    assert {lines for _, lines in results} == {200}
