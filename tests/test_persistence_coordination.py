"""Behavior contract for the coordination repository (3a-4)."""

from __future__ import annotations

import os
import time

import pytest

from persistence.authority.coordination import (
    CoordinationRepository, HandoffStatus, OwnerStamp, RecordedOwner,
)
from persistence.authority.subagents import SubagentState, SubagentWrite
from persistence.conversation.sessions import NewSession
from persistence.core.identity import DelegationId, SessionId
from persistence_assembly import open_persistence, profile_scope

SID = SessionId("s1")
OWNER = OwnerStamp(pid=os.getpid(), started_at=None)


@pytest.fixture()
def handle(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    h = open_persistence(profile_scope(home=home), eager=True)
    h.sessions.create(NewSession(session_id=SID, source="cli"))
    yield h
    h.close()


def test_locks_leases_hygiene_handoff(handle):
    repo = handle.coordination
    assert isinstance(repo, CoordinationRepository)
    assert handle.capabilities.transactional_claims is True
    assert repo.try_acquire_compression_lock(session_id=SID, holder="h1") is True
    assert repo.get_compression_lock_holder(session_id=SID) == "h1"
    assert repo.refresh_compression_lock(session_id=SID, holder="h1") is True
    repo.release_compression_lock(session_id=SID, holder="h1")
    assert repo.get_compression_lock_holder(session_id=SID) is None
    assert repo.try_acquire_turn_lease(session_id=SID, holder="t1") is True
    assert repo.turn_lease_expires_at(session_id=SID, holder="t1") is not None
    assert SID in repo.list_active_turn_lease_ids()
    assert repo.refresh_turn_lease(session_id=SID, holder="t1") is True
    repo.release_turn_lease(session_id=SID, holder="t1")
    assert repo.increment_hygiene_failure_streak(session_key="k1") == 1
    assert repo.increment_hygiene_failure_streak(session_key="k1") == 2
    repo.reset_hygiene_failure_streak(session_key="k1")
    assert repo.request_handoff(session_id=SID, platform="telegram") is True
    assert repo.get_handoff(session_id=SID).state is HandoffStatus.PENDING
    assert repo.has_pending_handoffs() is True
    assert repo.list_pending_handoffs()[0].session_id == SID
    assert repo.claim_handoff(session_id=SID) is True
    repo.complete_handoff(session_id=SID)
    assert repo.get_handoff(session_id=SID).state is HandoffStatus.COMPLETED


def test_delegation_delivery_and_subagent(handle):
    repo = handle.coordination
    did = DelegationId("del-1")
    repo.record_delegation_dispatch(delegation_id=did, origin_session="origin",
                                    origin_ui_session_id="ui-1", parent_session_id=SID,
                                    dispatched_at=time.time(), owner=OWNER,
                                    task={"goal": "g"}, origin_session_id=SID)
    assert repo.get_delegation(delegation_id=did).state == "running"
    assert repo.list_inflight_delegations()[0].delegation_id == did
    repo.record_delegation_completion(delegation_id=did, state="completed",
                                      completed_at=time.time(), event={"type": "done"},
                                      result={"ok": True})
    assert repo.has_replayable_completions() is True
    assert repo.take_replayable_completions()[0].delegation_id == did
    assert repo.claim_delivery(delegation_id=did, claim_id="c1") is True
    assert repo.complete_delivery(delegation_id=did, claim_id="c1") is True
    assert repo.list_finished_delegations(origin_ui_session_id="ui-1")[0].delegation_id == did
    repo.prune_delegation_ledger()
    assert repo.put_subagent(subagent_id="sub-1", expected=None, write=SubagentWrite(
        state=SubagentState.RESUMABLE, pinned=True, stop_cause=None,
        owner_pid=os.getpid(), owner_started_at=None,
        document={"goal": "g"}, expires_at=None)) is True
    record = repo.get_subagent(subagent_id="sub-1")
    assert record is not None and record.state is SubagentState.RESUMABLE
    assert repo.has_owed_subagents() is False
    assert repo.list_pinned_subagents(max_resumable=10)[0].subagent_id == "sub-1"


def test_delivery_obligation(handle):
    repo = handle.coordination
    repo.record_delivery_obligation(obligation_id="ob-1", session_key="k1", platform="telegram",
                                    chat_id="chat-1", thread_id=None, content="hello", owner=OWNER)
    assert RecordedOwner(pid=OWNER.pid, started_at=None) in repo.list_obligation_owners()
    repo.mark_obligation_attempting(obligation_id="ob-1")
    repo.mark_obligation_delivered(obligation_id="ob-1")
    assert repo.list_owned_failed_obligations(owner=OWNER) == ()
