"""Contract tests for the persistence core leaves (sync 3a-1).

The typed-contract leaves that depend on neither the assembly nor the
repository protocols: admin, artifacts, canonical, capabilities, context,
fences, health, io_guard. They have no live caller yet by design — the
assembly slice (3a-2) is what wires them to a store.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import threading
from pathlib import Path

import pytest


def test_canonical_json_is_the_one_encoding():
    from persistence.core.canonical import canonical_dumps, canonical_json
    from persistence.core.errors import AuthorityRefusal

    assert canonical_json({"b": 1, "a": "é"}) == '{"a":"é","b":1}'
    assert canonical_dumps([2, 1]) == "[2,1]"
    for bad in ([1], "x", {"a": float("nan")}, {"a": object()}):
        with pytest.raises(AuthorityRefusal):
            canonical_json(bad)


def test_capabilities_have_no_defaults_and_are_frozen():
    from persistence.core.capabilities import PersistenceCapabilities

    with pytest.raises(TypeError):
        PersistenceCapabilities()  # every assembly states its capabilities explicitly
    caps = PersistenceCapabilities(
        full_text_search=True, substring_search=True, transactional_claims=True,
        cross_process=True, remote=False, reopen_durability=True,
        authority_fences=True, durable_admissions=True, receipted_writes=True,
        physical_admin=True)
    with pytest.raises(dataclasses.FrozenInstanceError):
        caps.remote = True


def test_fences_are_distinct_opaque_counters():
    from persistence.core.fences import AuthorityEpoch, ExecutionGeneration, SessionRevision

    assert AuthorityEpoch(3) == 3 and SessionRevision(3) == 3 and ExecutionGeneration(3) == 3
    assert len({AuthorityEpoch, SessionRevision, ExecutionGeneration}) == 3


def test_profile_scope_identity_is_the_canonical_home_folder(tmp_path):
    from persistence.core.context import ProfileScope, canonical_home_key

    home = tmp_path / "profiles" / "coder"
    home.mkdir(parents=True)
    link = tmp_path / "linked-home"
    link.symlink_to(home, target_is_directory=True)
    assert ProfileScope(profile_dir=home, name="coder").thor_home_key == os.path.normcase(str(home.resolve()))
    # Label never selects storage: same folder, different labels, same scope.
    assert ProfileScope(profile_dir=link, name="a") == ProfileScope(profile_dir=home, name="b")
    assert len({ProfileScope(profile_dir=link, name="a"), ProfileScope(profile_dir=home, name="b")}) == 1
    assert ProfileScope(profile_dir=tmp_path / "x", name="p") != ProfileScope(profile_dir=tmp_path / "y", name="p")
    # A folder not on disk yet resolves leniently.
    missing = tmp_path / "not-yet" / ".." / "later"
    assert canonical_home_key(missing) == os.path.normcase(str(missing.resolve(strict=False)))
    scope = ProfileScope(profile_dir=home, name="p")
    with pytest.raises(dataclasses.FrozenInstanceError):
        scope.name = "q"
    with pytest.raises(ValueError):
        ProfileScope(profile_dir=home, name="")


def test_profile_scope_keeps_the_folder_it_resolved(tmp_path):
    from persistence.core.context import ProfileScope

    home_a, home_b = tmp_path / "a", tmp_path / "b"
    home_a.mkdir(); home_b.mkdir()
    link = tmp_path / "active-home"
    link.symlink_to(home_a, target_is_directory=True)
    scope = ProfileScope(profile_dir=link, name="active")
    link.unlink()
    link.symlink_to(home_b, target_is_directory=True)
    assert scope.profile_dir == home_a.resolve()
    assert ProfileScope(profile_dir=link, name="active") != scope


def test_session_artifacts_layout_and_best_effort_removal(tmp_path):
    from persistence.core.artifacts import SessionArtifacts

    tmp_path = tmp_path / "transcripts"
    tmp_path.mkdir()
    arts = SessionArtifacts(transcript_dir=tmp_path)
    for name in ("s1.json", "s1.jsonl", "session_s1.json", "request_dump_s1_2026.json",
                 "request_dump_s10_2026.json", "request_dump_s1.json"):
        (tmp_path / name).write_text("x")
    paths = {p.name for p in arts.paths_for("s1")}
    # The id matches literally: s10's dump and the suffix-less name are not s1's.
    assert paths == {"s1.json", "s1.jsonl", "session_s1.json", "request_dump_s1_2026.json"}
    arts.remove_for(["s1", "missing"])
    assert sorted(p.name for p in tmp_path.iterdir()) == ["request_dump_s1.json", "request_dump_s10_2026.json"]
    arts.remove_for([])  # no-op, never raises
    SessionArtifacts(transcript_dir=tmp_path / "gone").remove_for(["s1"])


def test_storage_health_contract_shapes():
    from persistence.core.health import StorageHealth, StorageProbe, StorageState

    assert StorageState.OK.value == "ok" and StorageState.CORRUPT.value == "corrupt"
    assert StorageProbe(status="ok", detail="not initialized").detail == "not initialized"

    class _Health:
        def storage_state(self):
            return StorageState.OK

        def probe(self):
            return StorageProbe(status="ok", detail=None)

    assert isinstance(_Health(), StorageHealth)


def test_admin_door_contract_shapes():
    from persistence.core.admin import (
        PHYSICAL_ADMIN, WRITE_PROBE_SKIPPED, AdminUnsupported, HealthCheckUnavailable,
        ProfileRepairAdmin, SessionRecoveryError, SessionRecoverySafetyError,
        SessionRecoverySourceError, StoreAdmin,
    )

    assert PHYSICAL_ADMIN == "physical_admin"
    assert "thor doctor --fix" in WRITE_PROBE_SKIPPED
    unsupported = AdminUnsupported(capability=PHYSICAL_ADMIN, backend_kind="memory")
    assert unsupported.backend_kind == "memory"
    # A probe that could not run is a reason string, not damage.
    assert isinstance(HealthCheckUnavailable("held"), str)
    assert issubclass(SessionRecoverySafetyError, SessionRecoveryError)
    assert issubclass(SessionRecoverySourceError, SessionRecoveryError)
    assert issubclass(SessionRecoveryError, RuntimeError)
    for verb in ("stats", "integrity_check", "repair_schema", "backup_to", "verify_file"):
        assert callable(getattr(StoreAdmin, verb))
    for verb in ("find_crossed_profile_sessions", "export_session_for_move"):
        assert callable(getattr(ProfileRepairAdmin, verb))


def _read_under(lock):
    from persistence.core.io_guard import check_storage_io

    with lock:
        check_storage_io("read")


def test_io_guard_raises_under_a_memory_lock(monkeypatch):
    from persistence.core import io_guard
    from persistence.core.io_guard import MemoryLock, StorageIOUnderMemoryLock, held_sections

    monkeypatch.setattr(io_guard, "_mode", "raise")
    with pytest.raises(StorageIOUnderMemoryLock, match=r"session_events .*test_persistence_core_leaves.py:_read_under"):
        _read_under(MemoryLock("session_events", threading.RLock()))
    assert held_sections() == ()
    io_guard.check_storage_io("read")  # nothing held: no report


def test_io_guard_allowlist_and_warn_once(monkeypatch, caplog):
    from persistence.core import io_guard
    from persistence.core.io_guard import MemoryLock

    monkeypatch.setattr(io_guard, "_mode", "raise")
    monkeypatch.setattr(io_guard, "allowlist", lambda: frozenset(
        {"session_store tests/test_persistence_core_leaves.py:_read_under"}))
    _read_under(MemoryLock("session_store"))  # known debt: no raise

    monkeypatch.setattr(io_guard, "_mode", "warn")
    monkeypatch.setattr(io_guard, "_warned", set())
    lock = MemoryLock("session_events", threading.RLock())
    with caplog.at_level(logging.WARNING, logger="persistence.core.io_guard"):
        _read_under(lock)
        _read_under(lock)
    assert sum("storage read while holding" in r.getMessage() for r in caplog.records) == 1


def test_io_guard_is_per_thread_and_tracks_out_of_order_release(monkeypatch):
    from persistence.core import io_guard
    from persistence.core.io_guard import MemoryLock, held_sections

    monkeypatch.setattr(io_guard, "_mode", "raise")
    lock, held, done = MemoryLock("session_events", threading.RLock()), threading.Event(), threading.Event()

    def hold():
        with lock:
            held.set()
            done.wait(5)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert held.wait(5)
        io_guard.check_storage_io("write")  # another thread's lock is not this thread's
    finally:
        done.set()
        holder.join(5)

    outer, inner = MemoryLock("session_events", threading.RLock()), MemoryLock("session_events", threading.RLock())
    outer.acquire()
    try:
        inner.acquire()
        try:
            outer.release()  # out-of-order release of a distinct same-name lock
            assert len(held_sections()) == 1
            with pytest.raises(RuntimeError):
                outer.release()  # double-release fails without corrupting tracking
            assert len(held_sections()) == 1
        finally:
            inner.release()
    finally:
        assert held_sections() == ()
