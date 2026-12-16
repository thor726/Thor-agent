"""Behavior contract for the admission repository (3a-4)."""

from __future__ import annotations

import sqlite3

import pytest

from persistence.authority.admissions import (
    AdmissionRepository, AdmissionStatus, GateRefusal, QueuedReplacement,
)
from persistence.conversation.sessions import NewSession
from persistence.core.errors import AuthorityRefusal
from persistence.core.identity import SessionId
from persistence_assembly import open_persistence, profile_scope

SID = SessionId("s1")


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


def _admit(repo, request="r1", payload=None, **kw):
    return repo.admit(epoch=1, principal_id="p1", session_id=SID, request_id=request,
                      payload=payload or {"text": "hi"}, **kw)


def test_admit_claim_settle_and_reads(handle):
    repo = handle.admissions
    assert isinstance(repo, AdmissionRepository)
    assert handle.capabilities.durable_admissions is True
    record, created = _admit(repo)
    assert created is True and record.status is AdmissionStatus.QUEUED
    again, created = _admit(repo)
    assert created is False and again.admission_id == record.admission_id
    with pytest.raises(AuthorityRefusal):
        _admit(repo, payload={"text": "other"})
    assert repo.find(principal_id="p1", session_id=SID, request_id="r1").admission_id == record.admission_id
    assert repo.get(admission_id=record.admission_id).admission_id == record.admission_id
    assert [r.admission_id for r in repo.list(session_id=SID)] == [record.admission_id]
    assert repo.has_pending(session_ids=[SID]) is True
    assert repo.pending_targets(statuses=frozenset({"queued"})) == frozenset({SID})
    assert repo.ledger_busy(SID, SID) is True
    claimed = repo.claim(epoch=1, session_id=SID)
    assert claimed.admission_id == record.admission_id and claimed.status is AdmissionStatus.STARTED
    assert claimed.generation is not None and claimed.transcript_mark >= 0
    assert repo.claim(epoch=1, session_id=SID) is None
    settled = repo.settle(epoch=1, admission_id=record.admission_id, generation=claimed.generation,
                          outcome="completed", result={"text": "done"})
    assert settled.status is AdmissionStatus.TERMINAL and settled.outcome == "completed"
    found = repo.settled_result(admission_id=record.admission_id)
    assert found is not None and found.result is not None
    assert repo.terminal_ids([record.admission_id]) == frozenset({record.admission_id})
    assert repo.latest_admission(session_id=SID, payload_marker="text").admission_id == record.admission_id
    assert repo.match(request_id="r1")[0].admission_id == record.admission_id


def test_gate_cancel_steer_return_and_unknown(handle):
    repo = handle.admissions
    with pytest.raises(AuthorityRefusal):
        _admit(repo, request="gated", gate=GateRefusal("queue_full"))
    first, _ = _admit(repo, request="a")
    second, _ = _admit(repo, request="b", payload={"text": "two"})
    cancelled = repo.cancel(epoch=1, admission_id=second.admission_id)
    assert cancelled.outcome == "cancelled"
    claimed = repo.claim(epoch=1, session_id=SID)
    third, _ = _admit(repo, request="c", payload={"text": "three"})
    steered, created = repo.steer(epoch=1, admission_id=third.admission_id, generation=claimed.generation)
    assert created is True and steered.outcome == "steering"
    assert repo.revert_steer(epoch=1, admission_id=third.admission_id, generation=claimed.generation) is True
    assert repo.mark_unknown(epoch=1, admission_id=first.admission_id, generation=claimed.generation) == "unknown"
    assert [r.admission_id for r in repo.list_unknown()] == [first.admission_id]
    resolved = repo.resolve_unknown(epoch=1, admission_id=first.admission_id, generation=claimed.generation)
    assert resolved.status is AdmissionStatus.TERMINAL
    # return_claim undoes a fresh claim
    claimed2 = repo.claim(epoch=1, session_id=SID)
    assert claimed2 is not None and claimed2 is not False
    returned = repo.return_claim(epoch=1, admission_id=claimed2.admission_id,
                                 generation=claimed2.generation,
                                 queued_owner_epoch=claimed2.queued_owner_epoch)
    assert returned.status is AdmissionStatus.QUEUED


def test_replaces_and_empty_reads(handle):
    repo = handle.admissions
    old, _ = _admit(repo, request="old")
    _new, created = _admit(repo, request="new", payload={"text": "new"},
                          replaces=QueuedReplacement(admission_id=old.admission_id))
    assert created is True
    assert repo.get(admission_id=old.admission_id).outcome == "cancelled"
    assert repo.webhook_ingress_payloads(chat_id="x") == []
    assert repo.unfinalized_webhook_admissions() == []
    assert repo.api_compaction_candidates() == []
    assert repo.compact_api_payloads(admission_ids=[]) == 0
    assert repo.settled_media() == []
    assert repo.retired_candidates("media") == []
    repo.record_retired_media([{"path": "/tmp/x.png"}])
    assert len(repo.retired_candidates("media")) == 1
    keys = [k for k, _ in repo.retired_candidates("media")]
    repo.drop_retired_candidates(keys)
    assert repo.retired_candidates("media") == []
    assert repo.recover(epoch=1) == 0
    assert repo.retired_replay(epoch=1, principal_id="p1", session_id=SID, request_id="new",
                               payload={"text": "new"}) is None
