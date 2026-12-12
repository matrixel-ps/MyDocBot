"""A7: single-change config saves keep another process's changes.

Each test loads the config into a "session", changes the file on disk as
another process would, applies one change through the real command path, and
checks the saved file holds both. TUI paths run headlessly via run_test() with
google_docs.get_service patched (no network, no real data directory).
"""
import json
from unittest.mock import MagicMock, patch

import pytest

from core import commands, config
from mydocbot_app import MyDocBotApp, ReadOnlyApp

BASE = {"default": "a", "aliases": {"a": "doc_a_000000000000000001", "b": "doc_b_000000000000000002"}}
OTHER_ID = "doc_x_000000000000000009"


def _write(path, cfg):
    with open(path, "w") as f:
        json.dump(cfg, f)


def _read(path):
    with open(path) as f:
        return json.load(f)


def _other_process_adds(path):
    cfg = _read(path)
    cfg["aliases"]["other"] = OTHER_ID
    _write(path, cfg)


@pytest.fixture
def session(tmp_config_path):
    _write(tmp_config_path, BASE)
    return config.load_config()


# ---- CLI / commands ----

def test_cmd_add_keeps_other_alias(tmp_config_path, session):
    _other_process_adds(tmp_config_path)
    commands.cmd_add(session, ["new", "doc_n_000000000000000003"])
    saved = _read(tmp_config_path)
    assert saved["aliases"]["other"] == OTHER_ID
    assert saved["aliases"]["new"] == "doc_n_000000000000000003"
    assert session["aliases"] == saved["aliases"]


def test_cmd_add_alias_added_elsewhere_reports_exists(tmp_config_path, session, capsys):
    cfg = _read(tmp_config_path)
    cfg["aliases"]["new"] = OTHER_ID
    _write(tmp_config_path, cfg)
    commands.cmd_add(session, ["new", "doc_n_000000000000000003"])
    assert "already exists" in capsys.readouterr().out
    assert _read(tmp_config_path)["aliases"]["new"] == OTHER_ID


def test_cmd_remove_keeps_other_alias_and_moves_default(tmp_config_path, session):
    _other_process_adds(tmp_config_path)
    with patch("builtins.input", return_value="y"):
        assert commands.cmd_remove(session, ["a"], None)
    saved = _read(tmp_config_path)
    assert "a" not in saved["aliases"]
    assert saved["aliases"]["other"] == OTHER_ID
    assert saved["default"] == "b"
    assert session == saved


def test_cmd_rename_keeps_other_alias_and_default(tmp_config_path, session):
    _other_process_adds(tmp_config_path)
    commands.cmd_rename(session, ["a", "z"])
    saved = _read(tmp_config_path)
    assert saved["aliases"]["z"] == BASE["aliases"]["a"] and "a" not in saved["aliases"]
    assert saved["aliases"]["other"] == OTHER_ID
    assert saved["default"] == "z"


def test_cmd_config_history_size_keeps_other_alias(tmp_config_path, session):
    _other_process_adds(tmp_config_path)
    commands.cmd_config(session, ["set", "history_size", "7"])
    saved = _read(tmp_config_path)
    assert saved["history_size"] == 7
    assert saved["aliases"]["other"] == OTHER_ID
    assert session["history_size"] == 7


def test_set_default_keeps_other_alias(tmp_config_path, session):
    _other_process_adds(tmp_config_path)
    config.set_default(session, "b")
    saved = _read(tmp_config_path)
    assert saved["default"] == "b"
    assert saved["aliases"]["other"] == OTHER_ID
    assert session == saved


def test_main_add_keeps_other_alias(tmp_config_path):
    import main
    _write(tmp_config_path, BASE)
    real_load = config.load_config

    def load_then_other_process_adds():
        cfg = real_load()
        _other_process_adds(tmp_config_path)
        return cfg

    with patch("main.config.load_config", load_then_other_process_adds), \
         patch("sys.argv", ["main.py", "--add", "new", "doc_n_000000000000000003"]):
        main.main()
    saved = _read(tmp_config_path)
    assert saved["aliases"]["other"] == OTHER_ID
    assert saved["aliases"]["new"] == "doc_n_000000000000000003"


# ---- read-only config ----

def test_read_config_add_keeps_other_alias(tmp_read_config_path):
    _write(tmp_read_config_path, BASE)
    session = config.load_read_config()
    cfg = _read(tmp_read_config_path)
    cfg["aliases"]["other"] = OTHER_ID
    _write(tmp_read_config_path, cfg)
    assert config.add_alias(session, "new", "doc_n_000000000000000003", read=True) is None
    saved = _read(tmp_read_config_path)
    assert set(saved["aliases"]) == {"a", "b", "other", "new"}
    assert session == saved


# ---- TUI ----

async def _settle(app, pilot):
    await app.workers.wait_for_complete()
    await pilot.pause()


async def _run(app_cls, path, change, check):
    _write(path, BASE)
    with patch("mydocbot_app.google_docs.get_service", return_value=MagicMock()), \
         patch("mydocbot_app.google_docs.fetch_doc", return_value={}), \
         patch("mydocbot_app.google_docs.parse_entries", return_value=[]), \
         patch("mydocbot_app.google_docs.fetch_doc_title", return_value=None):
        app = app_cls()
        async with app.run_test() as pilot:
            await _settle(app, pilot)
            cfg = _read(path)
            cfg["aliases"]["other"] = OTHER_ID
            _write(path, cfg)
            change(app)
            await _settle(app, pilot)
            saved = _read(path)
            assert saved["aliases"]["other"] == OTHER_ID
            check(saved, app)


def _check_added(saved, app):
    assert saved["aliases"]["new"] == "doc_n_000000000000000003"


@pytest.mark.asyncio
async def test_tui_add(tmp_config_path, tmp_tags_index_path, tmp_pending_path):
    await _run(MyDocBotApp, tmp_config_path,
               lambda app: app.cmd_add(["new", "doc_n_000000000000000003"]),
               _check_added)


@pytest.mark.asyncio
async def test_tui_remove(tmp_config_path, tmp_tags_index_path, tmp_pending_path):
    def check(saved, app):
        assert "b" not in saved["aliases"]
        assert saved["default"] == "a"
    await _run(MyDocBotApp, tmp_config_path, lambda app: app.cmd_remove(["b"]), check)


@pytest.mark.asyncio
async def test_tui_rename(tmp_config_path, tmp_tags_index_path, tmp_pending_path):
    def check(saved, app):
        assert saved["aliases"]["z"] == BASE["aliases"]["a"] and "a" not in saved["aliases"]
        assert saved["default"] == "z"
    await _run(MyDocBotApp, tmp_config_path, lambda app: app.cmd_rename(["a", "z"]), check)


@pytest.mark.asyncio
async def test_tui_history_size(tmp_config_path, tmp_tags_index_path, tmp_pending_path):
    def check(saved, app):
        assert saved["history_size"] == 9
        assert app._history_size == 9
    await _run(MyDocBotApp, tmp_config_path,
               lambda app: app.cmd_config(["set", "history_size", "9"]), check)


@pytest.mark.asyncio
async def test_read_tui_add(tmp_read_config_path, tmp_tags_index_path, tmp_pending_path):
    await _run(ReadOnlyApp, tmp_read_config_path,
               lambda app: app.cmd_add(["new", "doc_n_000000000000000003"]),
               _check_added)
