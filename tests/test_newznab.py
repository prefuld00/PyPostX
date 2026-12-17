"""Tests for NNTmux / newznab-tmux nzbadd client and conf blocks.

These unit tests use a **local mock HTTP server** — they do not hit a live
indexer. To verify a real indexer accepts an NZB, use the CLI:

  python -m pypostx.newznab_cli --conf ./PyPostX.conf \\
    --nzb ./tests/fixtures/newznab/sample.nzb

Production uploads still run automatically after Usenet COMPLETED when
``[newznab] enabled = true`` (see ``upload_after_usenet`` / scheduler).
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from pypostx.conf_loader import parse_conf_file
from pypostx.newznab import (
    find_nfo_for_source,
    post_nzbadd,
    upload_after_usenet,
)
from pypostx.settings import NewznabTarget, Settings

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "newznab"


class _NzbAddHandler(BaseHTTPRequestHandler):
    last_ctype = ""
    last_body = b""
    last_path = ""
    hit_count = 0

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        _NzbAddHandler.last_ctype = self.headers.get("Content-Type", "")
        _NzbAddHandler.last_body = self.rfile.read(length)
        _NzbAddHandler.last_path = self.path
        _NzbAddHandler.hit_count += 1
        body = json.dumps(
            {
                "success": True,
                "status": "staged",
                "name": "sample",
                "category": "5000",
                "files": {
                    "nzb": {"filename": "sample.nzb", "type": "nzb"},
                    "nfo": {"filename": "sample.nfo", "type": "nfo"},
                },
            }
        ).encode("utf-8")
        self.send_response(201)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A003
        return


@pytest.fixture()
def mock_nzbadd_server() -> str:
    _NzbAddHandler.hit_count = 0
    server = HTTPServer(("127.0.0.1", 0), _NzbAddHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()


def _minimal_conf_lines(*extra: str) -> str:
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


def test_conf_without_newznab_block_is_disabled(tmp_path: Path) -> None:
    """Regression: missing [newznab] must not imply enabled=true."""
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(_minimal_conf_lines(), encoding="utf-8")
    overrides = parse_conf_file(conf)
    assert overrides["newznab_enabled"] is False
    assert overrides["newznab_targets"] == ()


def test_parse_newznab_block(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(
        _minimal_conf_lines(
            "[newznab]",
            "enabled = true",
            "url = http://indexer.example.com",
            "apikey = TOKEN123",
            "cat = 5040",
            "upload_nfo = true",
        ),
        encoding="utf-8",
    )
    overrides = parse_conf_file(conf)
    assert overrides["newznab_enabled"] is True
    targets = overrides["newznab_targets"]
    assert len(targets) == 1
    assert targets[0].name == "default"
    assert targets[0].url == "http://indexer.example.com"
    assert targets[0].apikey == "TOKEN123"
    assert targets[0].cat == "5040"


def test_parse_multiple_named_newznab_targets(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(
        _minimal_conf_lines(
            "[newznab]",
            "enabled = true",
            "cat = 5000",
            "upload_nfo = true",
            "[newznab.local]",
            "url = http://192.168.1.10",
            "apikey = KEY_LOCAL",
            "[newznab.remote]",
            "enabled = true",
            "url = https://indexer.example.com",
            "apikey = KEY_REMOTE",
            "cat = 5040",
        ),
        encoding="utf-8",
    )
    overrides = parse_conf_file(conf)
    assert overrides["newznab_enabled"] is True
    targets = {t.name: t for t in overrides["newznab_targets"]}
    assert set(targets) == {"local", "remote"}
    assert targets["local"].apikey == "KEY_LOCAL"
    assert targets["local"].cat == "5000"
    assert targets["remote"].cat == "5040"
    assert targets["remote"].url == "https://indexer.example.com"


def test_master_disabled_skips_upload_even_with_targets(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(
        _minimal_conf_lines(
            "[newznab]",
            "enabled = false",
            "[newznab.local]",
            "url = http://indexer.example.com",
            "apikey = TOKEN123",
        ),
        encoding="utf-8",
    )
    overrides = parse_conf_file(conf)
    assert overrides["newznab_enabled"] is False
    settings = Settings(
        nntp_host="news.example.com",
        nntp_user="u",
        nntp_pass="p",
        groups=("alt.binaries.test",),
        newznab_enabled=False,
        newznab_targets=overrides["newznab_targets"],
    )
    assert settings.enabled_newznab_targets() == ()
    assert upload_after_usenet(settings=settings, nzb_path=FIXTURES / "sample.nzb") == []


def test_newznab_url_without_scheme_is_rejected(tmp_path: Path) -> None:
    """A bare host must not be silently upgraded to plaintext http://."""
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(
        _minimal_conf_lines(
            "[newznab]",
            "enabled = true",
            "host = indexer.lan",
            "apikey = TOKEN123",
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="no scheme"):
        parse_conf_file(conf)


def test_newznab_https_host_alias_keeps_scheme(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(
        _minimal_conf_lines(
            "[newznab]",
            "enabled = true",
            "host = https://indexer.lan/",
            "apikey = TOKEN123",
        ),
        encoding="utf-8",
    )
    overrides = parse_conf_file(conf)
    assert overrides["newznab_targets"][0].url == "https://indexer.lan"


def test_find_nfo_for_source(tmp_path: Path) -> None:
    release = tmp_path / "Release.Name-GROUP"
    release.mkdir()
    nfo = release / "Release.Name-GROUP.nfo"
    nfo.write_text("nfo", encoding="utf-8")
    (release / "file.bin").write_bytes(b"x")
    assert find_nfo_for_source(release) == nfo


def test_post_nzbadd_against_mock(mock_nzbadd_server: str) -> None:
    target = NewznabTarget(
        name="mock",
        enabled=True,
        url=mock_nzbadd_server,
        apikey="test-token",
        cat="5000",
        path="/api/v2/nzbadd",
        upload_nfo=True,
        timeout_sec=10.0,
    )
    result = post_nzbadd(
        target=target,
        nzb_path=FIXTURES / "sample.nzb",
        nfo_path=FIXTURES / "sample.nfo",
    )
    assert result.success
    assert result.status_code == 201
    assert result.target_name == "mock"
    assert _NzbAddHandler.last_path == "/api/v2/nzbadd"
    body = _NzbAddHandler.last_body
    assert b"test-token" in body
    assert b'name="api_token"' in body
    assert b'name="apikey"' in body
    assert b"sample.nzb" in body
    assert b"sample.nfo" in body
    assert b"5000" in body


def test_upload_after_usenet_posts_all_enabled_targets(mock_nzbadd_server: str) -> None:
    settings = Settings(
        nntp_host="news.example.com",
        nntp_user="u",
        nntp_pass="p",
        groups=("alt.binaries.test",),
        newznab_enabled=True,
        newznab_targets=(
            NewznabTarget(
                name="a",
                enabled=True,
                url=mock_nzbadd_server,
                apikey="tok-a",
                path="/api/v2/nzbadd",
                upload_nfo=False,
                timeout_sec=10.0,
            ),
            NewznabTarget(
                name="b",
                enabled=True,
                url=mock_nzbadd_server,
                apikey="tok-b",
                path="/api/v2/nzbadd",
                upload_nfo=False,
                timeout_sec=10.0,
            ),
            NewznabTarget(
                name="off",
                enabled=False,
                url=mock_nzbadd_server,
                apikey="tok-off",
            ),
        ),
    )
    results = upload_after_usenet(settings=settings, nzb_path=FIXTURES / "sample.nzb")
    assert len(results) == 2
    assert {r.target_name for r in results} == {"a", "b"}
    assert _NzbAddHandler.hit_count == 2


def test_upload_after_usenet_noop_when_disabled() -> None:
    settings = Settings(
        nntp_host="news.example.com",
        nntp_user="u",
        nntp_pass="p",
        groups=("alt.binaries.test",),
        newznab_enabled=False,
    )
    assert upload_after_usenet(settings=settings, nzb_path=FIXTURES / "sample.nzb") == []


def test_enabled_newznab_requires_key(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(
        _minimal_conf_lines(
            "[newznab]",
            "enabled = true",
            "url = http://indexer.example.com",
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="apikey"):
        parse_conf_file(conf)
