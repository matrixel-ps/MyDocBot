"""`/undo` over Discord (F12): parse_undo / undo_note in core.discord_handler and
its wiring in NoteBot. No network, no discord.py, no real token: the Google
service is a mock and the data directory is the conftest tmp dir."""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import core.config as cfg
import discord_bot
from core import discord_handler as dh
from core import undo

OWNER = 111111111111111111
STRANGER = 222222222222222222


@pytest.fixture
def docs(tmp_config_path, tmp_pending_path, tmp_tags_index_path, sample_config):
    cfg.save_config(sample_config)
    return sample_config


class FakeMessage:
    def __init__(self, content, author_id=OWNER, dm=True):
        self.content = content
        self.author = SimpleNamespace(id=author_id, bot=False)
        self.guild = None if dm else SimpleNamespace(id=1)
        self.replies = []

    async def reply(self, text, mention_author=True):
        self.replies.append(text)


def _bot():
    return discord_bot.NoteBot(service=MagicMock(), allowed_users={OWNER}, log=lambda line: None)


class TestParseUndo:
    @pytest.mark.parametrize("text,expected", [
        ("/undo", (True, None)),
        ("  /undo  ", (True, None)),
        ("/undo work", (True, "work")),
        ("/undo   work\n", (True, "work")),
        ("/undo work extra", (False, None)),
        ("/undone", (False, None)),
        ("please /undo", (False, None)),
        ("-d work /undo", (False, None)),
        ("hello", (False, None)),
    ])
    def test_cases(self, text, expected):
        assert dh.parse_undo(text) == expected


class TestUndoNote:
    def test_default_doc(self, docs):
        result = undo.UndoResult("undone", {"ts": "[10/25/26] (14:31)|"})
        with patch('core.undo.undo_last', return_value=result) as undo_last:
            status, reply = dh.undo_note("svc")
        undo_last.assert_called_once_with("svc", "doc_id_123")
        assert status == "undone"
        assert reply == undo.undo_message(result)

    def test_alias_targets_that_doc(self, docs):
        with patch('core.undo.undo_last', return_value=undo.UndoResult("nothing")) as undo_last:
            dh.undo_note("svc", "work")
        undo_last.assert_called_once_with("svc", "doc_id_456")

    def test_nothing_to_undo(self, docs):
        status, reply = dh.undo_note(MagicMock())
        assert status == "nothing"
        assert reply == undo.undo_message(undo.UndoResult("nothing"))

    def test_unknown_alias(self, docs):
        with patch('core.undo.undo_last') as undo_last:
            status, reply = dh.undo_note("svc", "nope")
        undo_last.assert_not_called()
        assert status == "error"
        assert reply == "Alias 'nope' not found. Available: log, work, personal"

    def test_no_docs_configured(self, tmp_config_path):
        status, reply = dh.undo_note("svc")
        assert status == "error"
        assert reply.startswith("No documents configured")


class TestNoteBotUndo:
    async def test_undo_replies_and_is_not_a_note(self, docs):
        message = FakeMessage("/undo")
        with patch('core.undo.undo_last', return_value=undo.UndoResult("nothing")) as undo_last, \
                patch('core.discord_handler.write_note') as write:
            await _bot().on_message(message)
        write.assert_not_called()
        assert undo_last.call_args.args[1] == "doc_id_123"
        assert message.replies == ["Nothing to undo for this doc."]

    async def test_undo_alias_targets_that_alias(self, docs):
        message = FakeMessage("/undo work")
        with patch('core.undo.undo_last', return_value=undo.UndoResult("nothing")) as undo_last, \
                patch('core.notes.submit_note') as submit:
            await _bot().on_message(message)
        submit.assert_not_called()
        assert undo_last.call_args.args[1] == "doc_id_456"

    async def test_last_bot_note_is_undone(self, docs):
        record = {"ts": "[10/25/26] (14:31)|", "text": "hi", "written": "x"}
        with patch('core.undo.last_write', return_value=record), \
                patch('core.parser.count_pending', return_value=0), \
                patch('core.google_docs.try_undo', return_value="undone") as try_undo, \
                patch('core.parser.unindex_note'), patch('core.undo._clear'):
            message = FakeMessage("/undo")
            await _bot().on_message(message)
        assert try_undo.call_args.args[1:] == ("doc_id_123", "x")
        assert message.replies == ["Removed the note from [10/25/26] (14:31)| from the doc."]

    async def test_unknown_alias_reply(self, docs):
        message = FakeMessage("/undo nope")
        await _bot().on_message(message)
        assert message.replies == ["Alias 'nope' not found. Available: log, work, personal"]

    async def test_non_allowlisted_user_is_ignored(self, docs):
        message = FakeMessage("/undo", author_id=STRANGER)
        with patch('core.undo.undo_last') as undo_last:
            await _bot().on_message(message)
        undo_last.assert_not_called()
        assert message.replies == []

    async def test_server_channel_is_ignored(self, docs):
        message = FakeMessage("/undo", dm=False)
        with patch('core.undo.undo_last') as undo_last:
            await _bot().on_message(message)
        undo_last.assert_not_called()
        assert message.replies == []

    async def test_undo_is_never_written_as_a_note(self, docs):
        service = MagicMock()
        bot = discord_bot.NoteBot(service=service, allowed_users={OWNER}, log=lambda line: None)
        with patch('core.notes.submit_note') as submit:
            for text in ("/undo", "/undo work", "/undo nope"):
                await bot.on_message(FakeMessage(text))
        submit.assert_not_called()
        service.documents.return_value.batchUpdate.assert_not_called()

    async def test_unexpected_error_still_replies(self, docs):
        message = FakeMessage("/undo")
        with patch('core.undo.undo_last', side_effect=RuntimeError("boom")):
            await _bot().on_message(message)
        assert message.replies == ["Something went wrong; nothing was undone. Check the bot's log."]
