"""`/tag ... --all` (F9): aggregate over every alias, CLI and TUI."""
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest

from core import commands, config, google_docs
from core import parser as prs
from core.parser import ReindexResult
from mydocbot_app import MyDocBotApp

CFG = {"default": "a", "aliases": {"a": "doc_a", "b": "doc_b"}}


def entry(doc_id, ts, preview):
    return {"doc_id": doc_id, "ts": ts, "preview": preview}


@pytest.fixture
def index(tmp_tags_index_path):
    prs.save_tags_index({
        "work": [entry("doc_a", "[10/01/26] (09:00)|", "a1 #work"),
                 entry("doc_b", "[10/02/26] (09:00)|", "b1 #work"),
                 entry("doc_b", "[11/02/26] (09:00)|", "b2 #work")],
        "home": [entry("doc_a", "[10/03/26] (09:00)|", "a2 #home")],
    })


def run(capsys, args, service=None):
    commands.cmd_tag(service, CFG, args, "a", "doc_a")
    return capsys.readouterr().out


def test_list_all(index, capsys):
    out = run(capsys, ["list", "--all"])
    assert "[a]" in out and "[b]" in out
    a, b = out.split("[b]")
    assert "#home" in a and "#work" in a and "#home" not in b and "#work" in b


def test_search_all_with_dates(index, capsys):
    out = run(capsys, ["search", "work", "--all"])
    assert "(3 notes)" in out and "[a]" in out and "[b]" in out
    out = run(capsys, ["search", "#work", "--since", "11/01/26", "--all"])
    assert "b2" in out and "b1" not in out and "[a]" not in out


def test_stats_all(index, capsys):
    out = run(capsys, ["stats", "--all"])
    assert "[a]" in out and "[b]" in out and "█" in out
    assert out.split("[b]")[1].count("#work") == 1


def test_reindex_all_one_line_per_alias(index, capsys, monkeypatch):
    monkeypatch.setattr(google_docs, "fetch_doc_title", lambda s, d: f"T-{d}")
    monkeypatch.setattr(prs, "reindex_doc", lambda s, d: ReindexResult("reindexed", 5, 2, 3, 1, 4))
    lines = run(capsys, ["reindex", "--all"]).splitlines()
    assert len(lines) == 2
    assert lines[0].startswith('[a] Reindexed "T-doc_a"') and lines[1].startswith('[b] Reindexed "T-doc_b"')


def test_reindex_all_failure_does_not_stop_others(index, capsys, monkeypatch):
    monkeypatch.setattr(google_docs, "fetch_doc_title", lambda s, d: d)

    def fake(service, doc_id):
        if doc_id == "doc_a":
            raise ConnectionError("offline")
        return ReindexResult("reindexed", 1, 1, 1, 0, 1)
    monkeypatch.setattr(prs, "reindex_doc", fake)
    lines = run(capsys, ["reindex", "--all"]).splitlines()
    assert "[a] Reindex failed" in lines[0] and "offline" in lines[0]
    assert lines[1].startswith("[b] Reindexed")


def test_without_all_is_single_doc(index, capsys, monkeypatch):
    out = run(capsys, ["list"])
    assert "#home" in out and "[a]" not in out
    out = run(capsys, ["search", "work"])
    assert "(1 notes)" in out and "a1" in out and "b1" not in out
    out = run(capsys, ["stats"])
    assert "#work" in out and "[a]" not in out
    monkeypatch.setattr(google_docs, "fetch_doc_title", lambda s, d: "Title")
    calls = []
    monkeypatch.setattr(prs, "reindex_doc", lambda s, d: calls.append(d) or ReindexResult("reindexed", 1, 1, 1, 0, 1))
    out = run(capsys, ["reindex"])
    assert calls == ["doc_a"] and out.startswith('Reindexed "Title"')


def test_usage_mentions_all():
    assert "--all" in commands.TAG_USAGE


# --- TUI ---

@asynccontextmanager
async def mounted(app):
    async with app.run_test() as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        yield pilot


@pytest.fixture
def app(tmp_config_path, sample_config, mock_service, tmp_tags_index_path, tmp_pending_path):
    config.save_config(sample_config)
    prs.save_tags_index({
        "work": [entry("doc_id_123", "[10/01/26] (09:00)|", "log note"),
                 entry("doc_id_456", "[10/02/26] (09:00)|", "work note")],
    })
    with patch('mydocbot_app.google_docs.get_service', return_value=mock_service):
        yield MyDocBotApp()


@pytest.mark.asyncio
async def test_tui_list_search_stats_all(app):
    async with mounted(app):
        for cmd in ('/tag list --all', '/tag search work --all', '/tag stats --all'):
            with patch.object(app, '_show_in_preview') as show:
                app.handle_command(cmd)
            text = show.call_args.args[0]
            assert "log" in text and "work" in text, cmd


@pytest.mark.asyncio
async def test_tui_reindex_all_reports_failures(app, monkeypatch):
    monkeypatch.setattr(google_docs, "fetch_doc_title", lambda s, d: d)

    def fake(service, doc_id):
        if doc_id == "doc_id_456":
            raise ConnectionError("offline")
        return ReindexResult("reindexed", 1, 1, 1, 0, 1)
    monkeypatch.setattr(prs, "reindex_doc", fake)
    async with mounted(app) as pilot:
        with patch.object(app, '_show_in_preview') as show, patch.object(app, 'update_status') as status:
            app.handle_command('/tag reindex --all')
            await app.workers.wait_for_complete()
            await pilot.pause()
        text = show.call_args.args[0]
        assert "[log]" in text
        assert "Reindex failed" in text and "Reindexed" in text
        assert status.call_args.args[0] == "Reindexed 2 of 3 aliases."
