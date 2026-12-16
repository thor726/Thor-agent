"""Behavior contract for the lineage repository (3a-4)."""

from __future__ import annotations

import pytest

from persistence.conversation.lineage import CompressionChild, LineageRepository
from persistence.conversation.messages import NewMessage
from persistence.conversation.sessions import NewSession
from persistence.core.identity import SessionId
from persistence_assembly import open_persistence, profile_scope


@pytest.fixture()
def handle(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    h = open_persistence(profile_scope(home=home), eager=True)
    yield h
    h.close()


def test_publish_child_and_walks(handle):
    lineage = handle.lineage
    assert isinstance(lineage, LineageRepository)
    handle.sessions.create(NewSession(session_id=SessionId("root"), source="cli"))
    handle.messages.append(SessionId("root"), NewMessage(role="user", content="hi"))
    stamps = lineage.publish_compression_child(
        SessionId("root"),
        CompressionChild(session_id=SessionId("child"), source="cli"),
        [NewMessage(role="user", content="summary handoff", compressed_summary=True)],
        require_compression_lease=False)
    assert len(stamps) == 1 and stamps[0].id > 0
    assert lineage.tip(SessionId("root")) == "child"
    assert lineage.chain(SessionId("root")) == ("root", "child")
    assert lineage.lineage(SessionId("child")) == ("root", "child")
    assert lineage.resume_lineage_ids(SessionId("child")) == ("root", "child")
    assert lineage.conversation_root(SessionId("child")) == "root"
    assert lineage.resolve_resume_target(SessionId("root")) == "child"
    child = handle.sessions.get(SessionId("child"))
    assert child is not None and lineage.is_compression_child(child)
    assert not lineage.is_fork_child(SessionId("child"))
    assert lineage.current_segments([SessionId("root")]) == {"root": "child"}
    assert lineage.tip(SessionId("missing")) == "missing"
    assert lineage.lineage(SessionId("missing")) == ()


def test_counters_and_deadline(handle):
    lineage = handle.lineage
    handle.sessions.create(NewSession(session_id=SessionId("s1"), source="cli"))
    lineage.set_compression_fallback_streak(SessionId("s1"), 3)
    assert lineage.compression_fallback_streak(SessionId("s1")) == 3
    lineage.set_compression_ineffective_count(SessionId("s1"), 2)
    assert lineage.compression_ineffective_count(SessionId("s1")) == 2
    assert lineage.increment_compression_overload_streak(SessionId("s1")) == 1
    assert lineage.compression_overload_streak(SessionId("s1")) == 1
    lineage.set_compression_recovery_deadline(SessionId("s1"), 9999999999.0)
    assert lineage.compression_recovery_deadline(SessionId("s1")) == 9999999999.0
    assert lineage.compression_fallback_streak(SessionId("missing")) == 0
