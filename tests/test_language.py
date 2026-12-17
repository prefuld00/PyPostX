"""Tests for lang/*.conf packs and language.py loader."""

from __future__ import annotations

from pathlib import Path

import pytest

from pypostx.conf_loader import load_settings, parse_conf_file
from pypostx.language import (
    ALL_KEYS,
    OPERATOR_KEYS,
    SECURITY_KEYS,
    available_languages,
    load_setting_help,
    normalize_language,
    operator_help,
    resolve_language_file,
    security_help,
    setting_help,
)
from pypostx.settings import Settings


def test_normalize_language_aliases() -> None:
    assert normalize_language("en") == "english"
    assert normalize_language("DE") == "german"
    assert normalize_language("deutsch") == "german"
    assert normalize_language("english") == "english"


_EXPECTED_PACKS = (
    "english",
    "german",
)


def test_available_languages_lists_all_packs() -> None:
    packs = available_languages()
    for name in _EXPECTED_PACKS:
        assert name in packs


def test_every_pack_covers_all_keys_and_is_translated() -> None:
    en = load_setting_help("english")
    assert set(en) == set(ALL_KEYS)
    for key in ALL_KEYS:
        assert en[key].strip()
        assert en[key] != key

    for name in _EXPECTED_PACKS:
        help_map = load_setting_help(name)
        assert set(help_map) == set(ALL_KEYS)
        for key in ALL_KEYS:
            assert help_map[key].strip(), f"{name}:{key} empty"
            assert help_map[key] != key, f"{name}:{key} untranslated"
        if name != "english":
            assert help_map["monitor_dir"] != en["monitor_dir"], name


def test_german_pack_reads_naturally() -> None:
    de = load_setting_help("german")
    assert "Überwachter Ordner" in de["monitor_dir"] or "Ordner" in de["monitor_dir"]


def test_operator_and_security_split() -> None:
    op = operator_help("english")
    sec = security_help("english")
    assert set(op) == set(OPERATOR_KEYS)
    assert set(sec) == set(SECURITY_KEYS)
    assert "monitor_dir" in op
    assert "obfuscate" in sec
    assert "obfuscate" not in op


def test_unknown_language_falls_back_to_english() -> None:
    path = resolve_language_file("not-a-real-pack")
    assert path.name == "english.conf"
    help_map = setting_help("not-a-real-pack")
    assert help_map["monitor_dir"] == load_setting_help("english")["monitor_dir"]


def test_settings_default_language() -> None:
    s = Settings()
    assert s.language == "english"


def test_settings_rejects_unknown_language() -> None:
    with pytest.raises(ValueError, match="language must be one of"):
        Settings(language="klingon")


def test_conf_language_alias(tmp_path: Path) -> None:
    conf = tmp_path / "PyPostX.conf"
    conf.write_text(
        "\n".join(
            [
                "monitor_dir = /tmp/mon",
                "output_dir = /tmp/nzb",
                "groups = alt.binaries.test",
                "lang = de",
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
    overrides = parse_conf_file(conf)
    assert overrides["language"] == "german"
    conf.chmod(0o600)  # load_settings refuses a config others can read
    settings = load_settings(conf)
    assert settings.language == "german"


def test_example_conf_default_language() -> None:
    example = Path(__file__).resolve().parents[1] / "PyPostX.conf.example"
    overrides = parse_conf_file(example)
    assert overrides.get("language", "english") == "english"
