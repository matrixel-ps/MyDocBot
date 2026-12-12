"""B15: rename_alias / set_default follow the on-disk config, not the session."""
import json

import pytest

from core import commands, config

BASE = {"default": "a", "aliases": {"a": "doc_a_000000000000000001", "b": "doc_b_000000000000000002"}}


def _write(path, cfg):
    with open(path, "w") as f:
        json.dump(cfg, f)


def _read(path):
    with open(path) as f:
        return json.load(f)


@pytest.fixture
def session(tmp_config_path):
    _write(tmp_config_path, BASE)
    return config.load_config()


def test_rename_after_other_process_removed_old(tmp_config_path, session, capsys):
    on_disk = {"default": "b", "aliases": {"b": BASE["aliases"]["b"]}}
    _write(tmp_config_path, on_disk)
    commands.cmd_rename(session, ["a", "z"])
    assert _read(tmp_config_path) == on_disk
    out = capsys.readouterr().out
    assert "Alias 'a' no longer exists (removed in another session)." in out
    assert "Renamed" not in out


def test_rename_returns_gone_reason(tmp_config_path, session):
    _write(tmp_config_path, {"default": "b", "aliases": {"b": "x"}})
    assert config.rename_alias(session, "a", "z") == "gone"


def test_rename_keeps_default_changed_by_other_process(tmp_config_path, session):
    _write(tmp_config_path, {"default": "b", "aliases": dict(BASE["aliases"])})
    assert config.rename_alias(session, "a", "z") is None
    saved = _read(tmp_config_path)
    assert saved["default"] == "b"
    assert saved["aliases"]["z"] == BASE["aliases"]["a"] and "a" not in saved["aliases"]


def test_rename_follows_disk_default_equal_to_old(tmp_config_path, session):
    _write(tmp_config_path, {"default": "b", "aliases": dict(BASE["aliases"])})
    config.rename_alias(session, "b", "y")
    assert _read(tmp_config_path)["default"] == "y"


def test_set_default_refused_when_alias_removed_on_disk(tmp_config_path, session):
    on_disk = {"default": "b", "aliases": {"b": BASE["aliases"]["b"]}}
    _write(tmp_config_path, on_disk)
    assert config.set_default(session, "a") == "gone"
    assert _read(tmp_config_path) == on_disk


def test_set_default_existing_alias_saved(tmp_config_path, session):
    assert config.set_default(session, "b") is None
    assert _read(tmp_config_path)["default"] == "b"


def test_rename_empty_config_falls_back_to_session(tmp_config_path):
    session = {"default": "a", "aliases": {"a": "doc_a_000000000000000001"}}
    assert config.rename_alias(session, "a", "z") is None
    saved = _read(tmp_config_path)
    assert saved["aliases"] == {"z": "doc_a_000000000000000001"}


@pytest.mark.parametrize("reason,alias,text", [
    ("exists", "n", "Alias 'n' already exists."),
    ("gone", "o", "Alias 'o' no longer exists (removed in another session)."),
    ("missing", "o", "Alias 'o' not found."),
])
def test_alias_failure_message(reason, alias, text):
    assert config.alias_failure_message(reason, alias) == text
