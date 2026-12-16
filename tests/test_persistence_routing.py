"""Behavior contract for the routing repository (3a-4)."""

from __future__ import annotations

import json

import pytest

from persistence.conversation.sessions import NewSession
from persistence.core.identity import SessionId
from persistence.gateway.routing import RoutingRepository
from persistence_assembly import open_persistence, profile_scope

SID = SessionId("s1")


@pytest.fixture()
def handle(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    h = open_persistence(profile_scope(home=home), eager=True)
    h.sessions.create(NewSession(session_id=SID, source="cli"))
    yield h
    h.close()


def test_routing_entries_and_peer(handle):
    repo = handle.routing
    assert isinstance(repo, RoutingRepository)
    entry = json.dumps({"session_id": SID})
    repo.upsert_routing_entry("agent:main:telegram:dm:1", entry)
    assert repo.load_routing_entries() == {"agent:main:telegram:dm:1": entry}
    assert repo.routing_entry_for_session(SID)["session_id"] == SID
    assert repo.route_retired("agent:main:telegram:dm:1", entry) is False
    repo.record_session_peer(SID, source="telegram", user_id="u1",
                             session_key="agent:main:telegram:dm:1", chat_id="1",
                             chat_type="dm")
    assert repo.latest_session_for_peer(source="telegram", session_key="agent:main:telegram:dm:1", chat_id="1", chat_type="dm") is not None
    skipped = repo.replace_routing_entries({"agent:main:telegram:dm:2": entry})
    assert skipped == set()
    assert list(repo.load_routing_entries()) == ["agent:main:telegram:dm:2"]
    assert repo.sweep_routing_entries_for_sessions([SID]) == 1
    assert repo.load_routing_entries() == {}
    assert repo.orphaned_sessions() == ()
    assert repo.never_active_keyed_sessions(older_than_days=0)[0].session_id == SID


def test_topic_mode_and_binding(handle):
    repo = handle.routing
    repo.prepare_topic_storage()
    repo.enable_topic_mode(chat_id="chat-1", user_id="u1")
    assert repo.is_topic_mode_enabled(chat_id="chat-1", user_id="u1") is True
    assert repo.bind_topic(chat_id="chat-1", thread_id="t1", user_id="u1",
                           session_key="k1", session_id=SID) is True
    binding = repo.get_topic_binding(chat_id="chat-1", thread_id="t1")
    assert binding is not None and binding.session_id == SID
    assert repo.list_topic_bindings_for_chat(chat_id="chat-1")[0].thread_id == "t1"
    assert repo.get_topic_binding_for_session(session_id=SID).thread_id == "t1"
    assert repo.is_session_linked_to_topic(session_id=SID) is True
    assert repo.delete_topic_binding(chat_id="chat-1", thread_id="t1") == 1
    repo.disable_topic_mode(chat_id="chat-1")
    assert repo.is_topic_mode_enabled(chat_id="chat-1", user_id="u1") is False
