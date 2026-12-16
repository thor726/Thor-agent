"""Behavior contract for the session binding repository (3a-4)."""

from __future__ import annotations

import sqlite3
import time

import pytest

from persistence.authority.bindings import (
    NewApiBinding, NewSessionBinding, SessionBindingRepository, local_session_id,
)
from persistence.authority.vocabulary import OwnerRule
from persistence.conversation.sessions import NewSession
from persistence.core.errors import AuthorityRefusal
from persistence.core.identity import SessionId
from persistence_assembly import open_persistence, profile_scope

OWNER = OwnerRule(host_subject="uid:1000", login_providers=frozenset(), messaging_labels=frozenset({"telegram"}))


@pytest.fixture()
def handle(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    h = open_persistence(profile_scope(home=home), eager=True)
    h.ready()
    conn = sqlite3.connect(home / "state.db")
    conn.execute("INSERT INTO runtime_epoch(singleton, epoch, instance_id) VALUES(1, 1, 'test') "
                 "ON CONFLICT(singleton) DO UPDATE SET epoch = 1")
    conn.commit()
    conn.close()
    yield h
    h.close()


def _binding(sid):
    return NewSessionBinding(
        profile_id="prof", principal_id="uid:1000", request_id="req-1", session_id=sid,
        route="local:prof:uid:1000:req-1",
        entry={"session_id": sid, "created_at": "2026-12-11T00:00:00+00:00",
               "updated_at": "2026-12-11T00:00:00+00:00", "origin": {"chat_id": "chat-1"}},
        policy={"source": "cli", "model": None, "cwd": None, "request_json": "{}"},
        created_source="cli", lineage=(sid,))


def test_reserve_receipt_and_lineage_reads(handle):
    repo = handle.bindings
    assert isinstance(repo, SessionBindingRepository)
    sid = local_session_id("prof", "uid:1000", "req-1")
    reserved = repo.reserve(epoch=1, binding=_binding(sid), owner=OWNER)
    assert reserved.created is True and reserved.binding.session_id == sid
    again = repo.reserve(epoch=1, binding=_binding(sid), owner=OWNER)
    assert again.created is False
    assert repo.receipt(sid).session_id == sid
    assert repo.local_session_ids() == [sid]
    assert repo.boot_session_ids() == [sid]
    assert repo.list_lineages()[0].owner == sid
    marks = repo.binding_marks(sid, lineage_of=sid)
    assert marks.policy is True and marks.lineage_owner == sid
    assert repo.lineage_owner(sid) == sid
    assert repo.conversation_ids(sid) == [sid]
    assert repo.validate_lineage(reserved.binding) == sid
    assert repo.restorable(reserved.binding).session_id == sid
    assert repo.compression_adoptable(reserved.binding) is False
    assert repo.target_has_history(sid) is False
    _owner, head = repo.handoff_head(sid)
    assert head == sid
    assert repo.release_handed_off_receipts(epoch=1, lanes=frozenset({"telegram"})) == {}
    scan = repo.legacy_adoption_scan(OWNER)
    assert sid in scan.marked
    handle.sessions.create(NewSession(session_id=SessionId("legacy-1"), source="cli"))
    assert repo.authorize_history(session_id=SessionId("legacy-1"), profile_id="prof",
                                  subject="uid:1000", may_create=True, owner=OWNER) is True
    assert repo.history_binding(sid) is None


def test_bind_api_and_declared(handle):
    repo = handle.bindings
    sid = SessionId("api-session-1")
    repo.bind_api(epoch=1, binding=NewApiBinding(
        session_id=sid, route="api:declared-1", storage_source="api_server", title=None,
        declared_key="declared-1", caller_key=None, origin={"user_id": "u1"},
        entry={"session_id": sid, "created_at": "2026-12-11T00:00:00+00:00", "updated_at": "2026-12-11T00:00:00+00:00", "origin": {"chat_id": "c1"}}, receipt={"profile_id": "prof", "session_id": sid,
        "route": "api:declared-1", "entry": {"session_id": sid}, "declared_key": "declared-1"},
        started_at=time.time()))
    bound = repo.api_binding(sid)
    assert bound is not None and bound.session_id == sid and bound.declared_key == "declared-1"
    assert repo.declared_session("declared-1") == sid
    assert repo.api_binding(SessionId("missing")) is None
    with pytest.raises(AuthorityRefusal):
        repo.receipt(SessionId("missing"))


def test_legacy_adoption_candidates(handle):
    handle.sessions.create(NewSession(session_id=SessionId("legacy-cli-1"), source="cli"))
    candidates = handle.bindings.legacy_adoption_candidates(subject="uid:1000")
    assert [str(c.session_id) for c in candidates] == ["legacy-cli-1"]
