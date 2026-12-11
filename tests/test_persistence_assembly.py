"""Behavior-contract tests for persistence_assembly (sync 3a-2).

``open_persistence(profile_scope(...))`` is the one door over the existing
``thor_state_registry``/``SessionDB`` store: lazy handle, registry refcount
respected, dict-shape surface identical to ``SessionDB``, capabilities and
health readable without opening (or creating) the store. Construction-site
migration is slice 3a-3; repository protocols per domain are 3a-4.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest


@pytest.fixture
def home(tmp_path):
    target = tmp_path / "profile-home"
    target.mkdir()
    return target


def _scope(home):
    from persistence_assembly import profile_scope

    return profile_scope(home=home)


def test_open_is_lazy_and_capabilities_health_create_nothing(home):
    from persistence.core.health import StorageState
    from persistence_assembly import open_persistence, storage_health, store_exists, store_location

    scope = _scope(home)
    assert store_location(scope) == home / "state.db"
    assert store_exists(scope) is False
    probe = storage_health(scope).probe()
    assert (probe.status, probe.detail) == ("ok", "not initialized")
    assert storage_health(scope).storage_state() is StorageState.OK

    handle = open_persistence(scope)
    try:
        assert handle.scope == scope
        assert handle.read_only is False
        caps = handle.capabilities
        assert caps.cross_process is True
        assert caps.reopen_durability is True
        assert caps.remote is False
        assert caps.physical_admin is False
        assert handle.health.probe().detail == "not initialized"
        assert not (home / "state.db").exists()  # nothing above opened the store
        handle.ready()
        assert (home / "state.db").exists()
        assert store_exists(scope) is True
        assert handle.health.probe().detail is None
    finally:
        handle.close()


def test_dict_shape_matches_direct_session_db(home):
    from persistence_assembly import open_persistence
    from persistence.sqlite.state.session_db import SessionDB

    with open_persistence(_scope(home), eager=True) as handle:
        handle.create_session("s1", "cli")
        via_handle = handle.get_session("s1")
        via_repo = handle.sessions.get("s1").as_session_row()
        assert isinstance(via_handle, dict)
        assert via_handle == via_repo
        assert via_handle["id"] == "s1" and via_handle["source"] == "cli"
        assert handle.get_session("missing") is None

        direct = SessionDB(db_path=home / "state.db")
        try:
            # Same database file: each side reads the other's writes.
            assert direct.get_session("s1")["id"] == "s1"
            direct.create_session("s2", "cli")
            assert handle.get_session("s2")["id"] == "s2"
            assert {row["id"] for row in handle.list_sessions_rich()} >= {"s1", "s2"}
        finally:
            direct.close()


def test_registry_refcount_is_respected(home):
    from persistence.sqlite.state import registry
    from persistence_assembly import open_persistence

    before = registry.stats()["total_refcounts"]
    first = open_persistence(_scope(home), eager=True)
    second = open_persistence(_scope(home), eager=True)
    try:
        # One shared generation, one reference per bound handle.
        assert first.session_db is second.session_db
        assert first.serves_same_store(second) is True
        assert registry.stats()["total_refcounts"] == before + 2
        first.close()
        first.close()  # idempotent: releases exactly once
        assert registry.stats()["total_refcounts"] == before + 1
        second.create_session("still-open", "cli")  # survivor unaffected
        assert second.get_session("still-open")["id"] == "still-open"
    finally:
        first.close()
        second.close()
    assert registry.stats()["total_refcounts"] == before
    with pytest.raises(RuntimeError):
        second.get_session("still-open")
    with pytest.raises(AttributeError):
        second.no_such_verb
    with pytest.raises(AttributeError):
        second._conn  # private SessionDB surface is not forwarded


def test_unbound_handle_close_acquires_nothing(home):
    from persistence.sqlite.state import registry
    from persistence_assembly import open_persistence

    before = registry.stats()
    handle = open_persistence(_scope(home))
    handle.close()
    assert registry.stats() == before
    assert not (home / "state.db").exists()


def test_reopen_durability_and_reader(home, tmp_path):
    from persistence_assembly import open_persistence, open_persistence_reader

    with open_persistence(_scope(home), eager=True) as handle:
        handle.create_session("durable", "cli")
    with open_persistence(_scope(home), eager=True) as handle:
        assert handle.get_session("durable")["id"] == "durable"

    with open_persistence_reader(home) as reader:
        assert reader.read_only is True
        assert reader.get_session("durable")["id"] == "durable"
    with open_persistence_reader(home / "state.db") as reader:
        assert reader.get_session("durable")["id"] == "durable"

    missing = tmp_path / "no-store"
    missing.mkdir()
    with pytest.raises(Exception):
        with open_persistence_reader(missing) as reader:
            reader.ready()
    assert not (missing / "state.db").exists()  # a reader never creates


def test_aio_view_awaits_dict_shape_verbs(home):
    from persistence_assembly import open_persistence

    with open_persistence(_scope(home), eager=True) as handle:
        handle.create_session("async-s", "cli")
        row = asyncio.run(handle.aio.sessions.get("async-s")).as_session_row()
        assert row["id"] == "async-s"


def test_unknown_provider_raises_before_creating_store(home):
    from persistence_assembly import open_persistence

    (home / "config.yaml").write_text("persistence:\n  provider: bogus\n")
    with pytest.raises(ValueError, match="bogus"):
        open_persistence(_scope(home), eager=True)
    assert not (home / "state.db").exists()


def test_admin_doors_answer_unsupported(home):
    from persistence.core.admin import PHYSICAL_ADMIN, AdminUnsupported
    from persistence_assembly import open_persistence, open_profile_repair, open_store_admin

    scope = _scope(home)
    for result in (open_store_admin(scope), open_profile_repair(scope, read_only=True)):
        assert isinstance(result, AdminUnsupported)
        assert result.capability == PHYSICAL_ADMIN
    with open_persistence(scope) as handle:
        assert handle.capabilities.physical_admin is False


def test_profile_scope_owner_and_home_key(home, tmp_path, monkeypatch):
    from persistence_assembly import profile_scope, store_home_key, store_owner_name
    from thor_constants import get_default_thor_root

    root = tmp_path / "root"
    named = root / "profiles" / "coder"
    named.mkdir(parents=True)
    (root / "config.yaml").write_text("{}\n")
    monkeypatch.setenv("THOR_HOME", str(root))

    assert profile_scope("coder").profile_dir == named.resolve()
    assert profile_scope("coder").name == "coder"
    assert profile_scope("default").profile_dir == get_default_thor_root().resolve()
    assert profile_scope().profile_dir == root.resolve()
    assert profile_scope(home=home).name == "default"
    assert store_owner_name(root) == "default"
    assert store_owner_name(named) == "coder"
    assert store_owner_name(home) is None

    from persistence_assembly import open_persistence

    with open_persistence(profile_scope(home=home), eager=True) as handle:
        assert store_home_key(handle) == handle.scope.thor_home_key
        assert store_home_key(handle.session_db) == handle.scope.thor_home_key
    assert store_home_key(object()) is None


def test_live_stores_and_close_under(home):
    from persistence_assembly import close_stores_under, live_stores, open_persistence

    handle = open_persistence(_scope(home), eager=True)
    try:
        handle.create_session("live", "cli")
        with live_stores() as handles:
            ours = [h for h in handles if h.scope == handle.scope]
            assert len(ours) == 1
            assert ours[0].get_session("live")["id"] == "live"
        assert handle.get_session("live")["id"] == "live"  # borrow released
    finally:
        handle.close()
    reopened = open_persistence(_scope(home), eager=True)
    assert close_stores_under(home) >= 1
    reopened.close()  # releasing a force-closed generation is safe


def test_transcript_write_patience_matches_session_db():
    from persistence_assembly import transcript_write_patience_s
    from persistence.sqlite.state.session_db import SessionDB

    assert transcript_write_patience_s() == SessionDB._TRANSCRIPT_WRITE_PATIENCE_S
