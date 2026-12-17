"""Tests for PyPostX.conf loader."""

from __future__ import annotations

from pathlib import Path

import pytest

from pypostx.conf_loader import load_settings, parse_conf_file
from pypostx.config import apply_security_lock, Settings


def test_parse_conf_and_security_lock(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(
        "\n".join(
            [
                "monitor_dir = /tmp/mon",
                "output_dir = /tmp/nzb",
                "groups = alt.binaries.test,alt.binaries.misc",
                "obfuscate = false",  # must be rejected
                "[server]",
                "host = news.example.com",
                "user = u1",
                "pass = secret",
                "connection = 12",
                "enabled = true",
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="security setting"):
        parse_conf_file(conf)


def test_history_and_db_mode_rejected_in_conf(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(
        "\n".join(
            [
                "monitor_dir = /tmp/mon",
                "output_dir = /tmp/nzb",
                "groups = alt.binaries.test",
                "history_mode = 0644",
                "[server]",
                "host = news.example.com",
                "user = u1",
                "pass = secret",
                "connection = 4",
                "enabled = true",
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="security setting"):
        parse_conf_file(conf)


def test_security_lock_forces_file_modes() -> None:
    weak = Settings(history_mode=0o644, db_mode=0o644)
    locked = apply_security_lock(weak)
    assert locked.history_mode == 0o600
    assert locked.db_mode == 0o600


def test_enabled_server_block(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(
        "\n".join(
            [
                "monitor_dir = /tmp/mon",
                "output_dir = /tmp/nzb",
                "groups = alt.binaries.test",
                "threads = 3",
                "[server]",
                "host = news.disabled.example",
                "user = skip",
                "pass = skip",
                "connection = 5",
                "enabled = false",
                "nzbCheck = false",
                "[server]",
                "host = news.active.example",
                "port = 443",
                "ssl = true",
                "user = u1",
                "pass = secret",
                "connection = 20",
                "enabled = true",
                "nzbCheck = true",
            ]
        ),
        encoding="utf-8",
    )
    conf.chmod(0o600)  # load_settings refuses a config others can read
    settings = load_settings(conf)
    assert settings.monitor_dir == Path("/tmp/mon")
    assert settings.nntp_host == "news.active.example"
    assert settings.nntp_port == 443
    assert settings.nntp_ssl is True
    assert settings.nntp_user == "u1"
    assert settings.nntp_pass == "secret"
    assert settings.connections == 20
    assert settings.post_check is True
    assert settings.threads == 3
    assert settings.obfuscate is True
    assert settings.compress is True
    assert settings.gen_pass is True


def test_two_enabled_servers_rejected(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(
        "\n".join(
            [
                "monitor_dir = /tmp/mon",
                "output_dir = /tmp/nzb",
                "groups = alt.binaries.test",
                "[server]",
                "host = a.example",
                "user = u",
                "pass = p",
                "connection = 1",
                "enabled = true",
                "[server]",
                "host = b.example",
                "user = u",
                "pass = p",
                "connection = 1",
                "enabled = true",
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="exactly one"):
        parse_conf_file(conf)


def test_no_enabled_server_rejected(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(
        "\n".join(
            [
                "monitor_dir = /tmp/mon",
                "output_dir = /tmp/nzb",
                "groups = alt.binaries.test",
                "[server]",
                "host = a.example",
                "user = u",
                "pass = p",
                "connection = 1",
                "enabled = false",
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="no \\[server\\] has enabled"):
        parse_conf_file(conf)


def test_operator_keys_after_server_block(tmp_path: Path) -> None:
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
                "connection = 12",
                "enabled = true",
                "nzbCheck = true",
                "threads = 6",
                "rar_size = 100",
                "post_check_rounds = 2",
                "post_check_delay_sec = 1.5",
                "post_check_stat_retries = 4",
            ]
        ),
        encoding="utf-8",
    )
    overrides = parse_conf_file(conf)
    assert overrides["threads"] == 6
    assert overrides["rar_size"] == 100
    assert overrides["post_check"] is True
    assert overrides["post_check_rounds"] == 2
    assert overrides["post_check_delay_sec"] == 1.5
    assert overrides["post_check_stat_retries"] == 4
    assert overrides["nntp_host"] == "news.example.com"
    assert overrides["connections"] == 12


def test_example_conf_loads_keys_after_server() -> None:
    example = Path(__file__).resolve().parents[1] / "PyPostX.conf.example"
    overrides = parse_conf_file(example)
    assert overrides["threads"] == 8
    assert overrides["rar_size"] == 500
    assert overrides["par2_pct"] == 100
    assert overrides["post_check"] is True
    assert overrides["post_check_rounds"] == 3
    assert overrides["post_check_delay_sec"] == 0
    assert overrides["post_check_stat_retries"] == 3
    assert "work_dir" not in overrides
    assert "error_dir_name" not in overrides


def test_apply_security_lock_forces_flags() -> None:
    weak = Settings(obfuscate=False, compress=False, gen_pass=False, gen_name=False)
    locked = apply_security_lock(weak)
    assert locked.obfuscate and locked.compress and locked.gen_pass and locked.gen_name
