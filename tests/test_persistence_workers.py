"""Behavior contract for the worker execution repository (3a-4)."""

from __future__ import annotations

import sqlite3
import time

import pytest

from persistence.conversation.sessions import NewSession, TitleSource
from persistence.core.errors import AuthorityRefusal
from persistence.core.fences import AuthorityEpoch, ExecutionGeneration
from persistence.core.identity import SessionId
from persistence.workers.compression import WorkerCooldown
from persistence.workers.delegations import (
    WorkerDelegationClaim, WorkerDelegationCompletion, WorkerDelegationDispatch,
)
from persistence.workers.executions import (
    WorkerExecutionId, WorkerExecutionRepository, WorkerKind, WorkerStatus, WorkerTurnLease,
)
from persistence_assembly import open_persistence, profile_scope

EPOCH = AuthorityEpoch(1)
GEN = ExecutionGeneration(0)
SID = SessionId("s1")
EID = WorkerExecutionId("exec-1")
SECRET = "adoption-secret-0123456789"


@pytest.fixture()
def handle(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    h = open_persistence(profile_scope(home=home), eager=True)
    h.sessions.create(NewSession(session_id=SID, source="cli"))
    conn = sqlite3.connect(home / "state.db")
    conn.execute("INSERT INTO runtime_epoch(singleton, epoch, instance_id) VALUES(1, 1, 'test') "
                 "ON CONFLICT(singleton) DO UPDATE SET epoch = 1")
    conn.commit()
    conn.close()
    yield h
    h.close()


def _kw(sequence):
    return dict(epoch=EPOCH, execution_id=EID, session_id=SID, generation=GEN, sequence=sequence)


def test_register_adopt_and_receipt_stream(handle):
    workers = handle.worker_executions
    assert isinstance(workers, WorkerExecutionRepository)
    assert handle.capabilities.receipted_writes is True
    assert workers.has_live_worker() is False
    record = workers.register(epoch=EPOCH, execution_id=EID, session_id=SID, generation=GEN,
                              kind=WorkerKind.COMPUTE, adoption_secret=SECRET)
    assert record.status is WorkerStatus.REGISTERED and record.kind is WorkerKind.COMPUTE
    assert workers.has_live_worker() is True
    assert workers.execution_session(execution_id=EID) == SID
    verified = workers.verify_claim(execution_id=EID, session_id=SID, generation=GEN,
                                    adoption_secret=SECRET)
    assert verified.execution_id == EID
    with pytest.raises(AuthorityRefusal):
        workers.verify_claim(execution_id=EID, session_id=SID, generation=GEN,
                             adoption_secret="wrong-secret-0123456789")
    adopted = workers.adopt(epoch=EPOCH, execution_id=EID, session_id=SID, generation=GEN,
                            adoption_secret=SECRET)
    assert adopted.status is WorkerStatus.RUNNING
    appended = workers.append_transcript(
        **_kw(1), messages=[{"role": "user", "content": "hi"}])
    assert appended.count == 1 and appended.annotations[0].as_wire()["_row_id"] > 0
    replay = workers.append_transcript(**_kw(1), messages=[{"role": "user", "content": "hi"}])
    assert replay.count == 1
    with pytest.raises(AuthorityRefusal):
        workers.append_transcript(**_kw(1), messages=[{"role": "user", "content": "other"}])
    with pytest.raises(AuthorityRefusal):
        workers.append_transcript(**_kw(9), messages=[{"role": "user", "content": "skip"}])
    title = workers.set_session_title(**_kw(2), title="Worker title", source=TitleSource.USER)
    assert title.value is True
    assert workers.latest_conversation_role(**_kw(3)) == "user"
    workers.record_usage(**_kw(4), input_tokens=10, output_tokens=5)
    lease = WorkerTurnLease(holder="turn-1", ttl_seconds=60.0)
    assert workers.acquire_turn_lease(**_kw(5), lease=lease) is True
    assert workers.renew_turn_lease(**_kw(6), lease=lease) is True
    workers.cleanup_turn_lease(**_kw(7), target_session_id=SID, holder="turn-1")
    assert workers.acquire_compression_lock(**_kw(8), lease=lease) is True
    assert workers.compression_lock_holder(**_kw(9)) == "turn-1"
    workers.record_compression_cooldown(
        **_kw(10), cooldown=WorkerCooldown(cooldown_until=time.time() + 60, error="boom"))
    workers.clear_compression_cooldown(**_kw(11))
    workers.set_compression_fallback_streak(**_kw(12), streak=2)
    assert workers.compression_watermark(**_kw(13)) >= 0
    context = workers.compression_session_context(**_kw(14), target_session_id=SID)
    assert context["id"] == SID
    view = workers.compression_lineage_view(**_kw(15), target_session_id=SID)
    assert view.root == SID and view.tip == SID
    history = workers.compression_history(
        **_kw(16), target_session_id=SID, include_ancestors=False, include_inactive=False,
        repair_alternation=False, include_row_ids=True, include_compacted=False)
    assert [row["content"] for row in history] == ["hi"]
    assert workers.claim_origin(execution_id=EID, session_id=SID) == SID
    assert workers.publication_target(
        execution_id=EID, session_id=SID, generation=GEN, sequence=17,
        operation="transcript.append", payload={}) == SID
    workers.finish(**_kw(17))
    assert workers.has_live_worker() is False


def test_delegation_ledger_and_child_reservation(handle):
    workers = handle.worker_executions
    workers.register(epoch=EPOCH, execution_id=EID, session_id=SID, generation=GEN,
                     kind=WorkerKind.COMPUTE, adoption_secret=SECRET)
    dispatch = WorkerDelegationDispatch(
        delegation_id="d1", task={"goal": "g"}, dispatched_at=time.time(), session_key="",
        parent_session_id=SID, origin_ui_session_id="", origin_session_id="")
    workers.dispatch_delegation(**_kw(1), dispatch=dispatch, worker_pid=12345, worker_birth=1.0,
                                owner_started_at=1700000000)
    view = workers.read_delegation(**_kw(2), delegation_id="d1", worker_pid=12345, worker_birth=1.0)
    assert view.state == "running"
    event = {"type": "async_delegation", "delegation_id": "d1", "status": "completed",
             "completed_at": time.time(), "session_key": "", "parent_session_id": SID,
             "origin_ui_session_id": "", "origin_session_id": ""}
    workers.complete_delegation(
        **_kw(3), completion=WorkerDelegationCompletion(event=event, result={"ok": True}),
        worker_pid=12345, worker_birth=1.0)
    pending = workers.pending_delegation_event(execution_id=EID, session_id=SID, delegation_id="d1")
    assert pending is not None and pending["status"] == "completed"
    claim = WorkerDelegationClaim(delegation_id="d1", claim_id="c1")
    assert workers.claim_delegation_delivery(
        **_kw(4), claim=claim, worker_pid=12345, worker_birth=1.0) is True
    assert workers.ack_delegation_delivery(
        **_kw(5), claim=claim, worker_pid=12345, worker_birth=1.0) is True
    reservation = workers.reserve_child(
        **_kw(6), secret="child-secret-0123456789", profile_id="default", pid=12345, birth=1.0,
        principal="uid:1000", max_concurrent_children=2, max_spawn_depth=1)
    assert reservation.child is not None
    assert reservation.child.execution_id.startswith("exec-1/child:")
    workers.finish(**_kw(7))
