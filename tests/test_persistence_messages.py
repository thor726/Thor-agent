"""Behavior contract for the messages repository (3a-4).

Drives the typed repository over a real on-disk store through the
persistence handle: append/batch/replace stamps, replay and display
reads, paging cursors, cooldown, reactions, resume guard and the
user-turn rewind plan.
"""

from __future__ import annotations

import time

import pytest

from persistence.conversation.messages import (
    ConversationMessage,
    MessageRepository,
    NewMessage,
    ReplaceMode,
    ResumeTooLarge,
    RewindTargetUnavailable,
    TranscriptRead,
    TranscriptView,
    stamp_live,
)
from persistence.conversation.sessions import NewSession
from persistence_assembly import open_persistence, profile_scope
from persistence.core.identity import MessageId, SessionId


@pytest.fixture()
def handle(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    h = open_persistence(profile_scope(home=home), eager=True)
    yield h
    h.close()


@pytest.fixture()
def messages(handle):
    assert isinstance(handle.messages, MessageRepository)
    return handle.messages


@pytest.fixture()
def sid(handle):
    handle.sessions.create(NewSession(session_id=SessionId("s1"), source="cli"))
    return SessionId("s1")


def test_append_batch_replace_and_replay(messages, sid):
    row_id = messages.append(sid, NewMessage(role="user", content="hello"))
    assert row_id > 0
    live = [{"role": "assistant", "content": "hi there"},
            {"role": "user", "content": "again"}]
    result = messages.append_batch(sid, [NewMessage.from_live(m) for m in live])
    assert result.inserted == 2
    stamp_live(live, result)
    assert live[0]["_row_id"] == int(result.outcomes[0].id)
    replay = messages.read_conversation(sid)
    assert [m.role for m in replay] == ["user", "assistant", "user"]
    assert replay[0].as_openai_message()["content"] == "hello"
    assert messages.display_count(sid) == 3
    replaced = messages.replace_transcript(
        sid, [NewMessage(role="user", content="only")], ReplaceMode.DESTRUCTIVE)
    assert [int(i) for i in replaced.survivor_ids]
    assert messages.display_count(sid) == 1
    assert messages.read_conversation(sid)[0].content == "only"


def test_transcript_paging_and_probes(messages, sid):
    for i in range(5):
        messages.append(sid, NewMessage(
            role="user" if i % 2 == 0 else "assistant", content=f"m{i}"))
    page = messages.read_transcript_page(
        sid, TranscriptRead(limit=2, latest=True))
    assert [r.as_wire_row()["content"] for r in page.rows] == ["m3", "m4"]
    assert page.has_more and page.next_cursor is not None
    older = messages.read_transcript_page(
        sid, TranscriptRead(limit=2, latest=True, before_cursor=page.next_cursor))
    assert [r.as_wire_row()["content"] for r in older.rows] == ["m1", "m2"]
    assert messages.display_count(sid) == 5
    assert messages.latest_row_id(sid) == page.rows[1].id
    assert messages.latest_conversation_role(sid) == "user"
    assert messages.message_role(sid, page.rows[0].id) == "assistant"
    display = messages.read_transcript(
        sid, TranscriptRead(view=TranscriptView.DISPLAY))
    assert len(display) == 5
    timeline = messages.read_session_timeline(sid)
    assert [e.preview for e in timeline.entries] == ["m0", "m2", "m4"]


def test_cooldown_reactions_and_resume_guard(messages, sid):
    row_id = messages.append(sid, NewMessage(role="user", content="x"))
    messages.record_compression_cooldown(sid, time.time() + 3600, "boom")
    cooldown = messages.read_compression_cooldown(sid, time.time())
    assert cooldown is not None and cooldown.error == "boom"
    snap = messages.read_compression_cooldown_snapshot(sid)
    assert snap.present and snap.error == "boom"
    messages.clear_compression_cooldown(sid)
    assert messages.read_compression_cooldown(sid, time.time()) is None
    reactions = messages.set_reaction(sid, row_id, "👍", author="user")
    assert reactions and reactions[0].emoji == "👍"
    unseen = messages.take_unseen_reactions(sid)
    assert unseen and unseen[0].row_id == row_id
    messages.append(sid, NewMessage(role="assistant", content="y"))
    with pytest.raises(ResumeTooLarge) as excinfo:
        messages.assert_resume_safe(sid, max_messages=1)
    assert excinfo.value.limit == 1
    assert messages.assert_resume_safe(sid, max_messages=10) == 2


def test_rewind_plan_and_unavailable(messages, sid):
    messages.append(sid, NewMessage(role="user", content="first"))
    messages.append(sid, NewMessage(role="assistant", content="reply"))
    messages.append(sid, NewMessage(role="user", content="second"))
    plan = messages.plan_user_turn_rewind(sid, 1, require_retryable=True)
    assert plan.live_text == "second"
    assert plan.user_ordinal == 1
    with pytest.raises(RewindTargetUnavailable):
        messages.plan_user_turn_rewind(sid, 99)


def test_conversation_message_round_trip():
    msg = ConversationMessage.from_openai_message(
        {"role": "user", "content": "hi", "_db_persisted": True, "_row_id": 7})
    assert msg.row_id == MessageId(7)
    assert msg.as_openai_message()["_row_id"] == 7
    with pytest.raises(ValueError):
        ConversationMessage.from_openai_message({"role": "user", "bogus": 1})
