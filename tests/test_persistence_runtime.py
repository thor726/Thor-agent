"""Behavior contract for the session runtime repository (3a-4)."""

from __future__ import annotations

import pytest

from persistence.authority.runtime import (
    ApiGenerations, DeferredPick, Rename, SessionRuntimeRepository,
)
from persistence.authority.vocabulary import OwnerRule
from persistence.conversation.sessions import NewSession
from persistence.core.identity import SessionId
from persistence_assembly import open_persistence, profile_scope

SID = SessionId("s1")
OWNER = OwnerRule(host_subject="uid:1000", login_providers=frozenset(), messaging_labels=frozenset())


@pytest.fixture()
def handle(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    h = open_persistence(profile_scope(home=home), eager=True)
    h.sessions.create(NewSession(session_id=SID, source="cli"))
    yield h
    h.close()


def test_epoch_viewer_close_and_reads(handle):
    repo = handle.runtime
    assert isinstance(repo, SessionRuntimeRepository)
    assert handle.capabilities.authority_fences is True
    assert repo.current_epoch() is None
    epoch = repo.begin_epoch(instance_id="test-1")
    assert epoch == 1 and repo.current_epoch() == 1
    repo.store_viewer_close(epoch=epoch, session_id=SID, record="close-1")
    assert repo.viewer_close(SID) == "close-1"
    assert repo.viewer_closes() == [(SID, "close-1")]
    assert repo.forget_viewer_close(epoch=epoch, session_id=SID, record="close-1") is True
    assert repo.viewer_close(SID) is None
    assert repo.forget_finished_viewer_closes(epoch=epoch) == 0
    assert repo.has_mutation_receipt("p1", SID, "r1") is False
    assert repo.retired_session(SID) is False
    assert repo.expiring_retirements([SID]) == set()
    assert repo.pending_ledger_status("route-1") is None
    assert repo.policy_picks(SID) == set()
    pick = repo.first_generation(ApiGenerations(session_id=SID))
    assert pick.generation == 0 and pick.session_id == SID
    footprint = repo.delete_footprint(SID, OWNER)
    assert SID in footprint.targets


def test_mutate_rename_and_deferred_pick(handle):
    repo = handle.runtime
    epoch = repo.begin_epoch(instance_id="test-1")
    outcome = repo.mutate(epoch, principal_id="p1", session_id=SID, request_id="rename-1",
                          expected_revision=0, command=Rename(title="New title"), owner=OWNER)
    assert outcome.replayed is False
    replay = repo.mutate(epoch, principal_id="p1", session_id=SID, request_id="rename-1",
                         expected_revision=0, command=Rename(title="New title"), owner=OWNER)
    assert replay.replayed is True
    assert repo.has_mutation_receipt("p1", SID, "rename-1") is True
    stored = repo.defer_model_pick(epoch, key="k1", digest="d1", session_id=SID,
                                   pick=DeferredPick(operation="model", principal_id="p1",
                                                     request_id="pick-1", payload={"model": "m"},
                                                     shown="m"))
    assert stored
    found = repo.deferred_pick(SID)
    assert found is not None and found.pick
    repo.mark_deferred_pick_asked(SID, stored=found.stored, confirm="yes")
    repo.forget_deferred_pick(SID, stored=repo.deferred_pick(SID).stored)
    assert repo.deferred_pick(SID) is None
