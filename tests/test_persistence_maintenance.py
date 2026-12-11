"""Behavior contract for the maintenance repository (3a-4)."""

from __future__ import annotations

import sqlite3
import time

import pytest

from persistence.conversation.messages import NewMessage
from persistence.conversation.sessions import NewSession
from persistence.core.errors import ExportTooLarge
from persistence.core.identity import SessionId
from persistence.housekeeping.maintenance import (
    ForeignOrigin, ForeignTurn, PruneCriteria, SessionMaintenance,
)
from persistence_assembly import open_persistence, profile_scope


@pytest.fixture()
def handle(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    h = open_persistence(profile_scope(home=home), eager=True)
    h._test_home = home
    yield h
    h.close()


def _backdate(handle, sid, *, started_days_ago, ended=True):
    conn = sqlite3.connect(handle._test_home / "state.db")
    started = time.time() - started_days_ago * 86400
    conn.execute(
        "UPDATE sessions SET started_at = ?, ended_at = ?, end_reason = ?, last_activity_at = ? WHERE id = ?",
        (started, started + 60 if ended else None, "done" if ended else None, started, sid))
    conn.execute("UPDATE messages SET timestamp = ? WHERE session_id = ?", (started, sid))
    conn.commit()
    conn.close()


def test_prune_selection_and_delete(handle):
    maint = handle.maintenance
    assert isinstance(maint, SessionMaintenance)
    handle.sessions.create(NewSession(session_id=SessionId("old"), source="cli"))
    handle.messages.append(SessionId("old"), NewMessage(role="user", content="hi"))
    handle.sessions.create(NewSession(session_id=SessionId("fresh"), source="cli"))
    _backdate(handle, "old", started_days_ago=100)
    _backdate(handle, "fresh", started_days_ago=1)
    candidates = maint.list_prune_candidates(90)
    assert [c.session_id for c in candidates] == ["old"]
    assert candidates[0].message_count == 1
    assert maint.count_prune_matches(90) == 1
    assert maint.count_open_prune_matches(90) == 0
    estimate = maint.prune_reclaim_estimate(90)
    assert estimate.prunable == 1 and estimate.total == 2 and estimate.prunable_bytes > 0
    assert estimate.total_bytes is not None and estimate.total_bytes >= estimate.prunable_bytes
    with pytest.raises(ValueError):
        maint.prune_sessions(90, criteria=PruneCriteria(include_open=True), media_root="")
    result = maint.prune_sessions(90, media_root="")
    assert result.count == 1 and result.deleted_ids == ("old",)
    assert handle.sessions.get(SessionId("old")) is None
    assert handle.sessions.get(SessionId("fresh")) is not None


def test_ghost_and_stale_open_and_sweep(handle):
    maint = handle.maintenance
    handle.sessions.create(NewSession(session_id=SessionId("ghost"), source="tui"))
    _backdate(handle, "ghost", started_days_ago=2)
    handle.sessions.create(NewSession(session_id=SessionId("stale"), source="cron"))
    _backdate(handle, "stale", started_days_ago=2, ended=False)
    handle.sessions.create(NewSession(session_id=SessionId("live-cli"), source="cli"))
    _backdate(handle, "live-cli", started_days_ago=2, ended=False)
    assert maint.prune_empty_ghost_sessions(media_root="") == ("ghost",)
    assert maint.prune_stale_open_empty_sessions(media_root="") == ("stale",)
    assert handle.sessions.get(SessionId("live-cli")) is not None
    swept = maint.sweep_orphaned_sessions(max_idle_seconds=3600, sources=("cli",),
                                          respect_gateway_heartbeats=False)
    assert swept == ("live-cli",)
    record = handle.sessions.get(SessionId("live-cli"))
    assert record is not None and record.end_reason == "startup_orphan_reap"
    assert maint.compact_settled_results() == 0


def test_export_import_foreign_and_probes(handle, tmp_path):
    maint = handle.maintenance
    handle.sessions.create(NewSession(session_id=SessionId("s1"), source="cli", cwd=str(tmp_path)))
    handle.messages.append(SessionId("s1"), NewMessage(role="user", content="hello"))
    exported = maint.export_session(SessionId("s1"))
    assert exported is not None
    assert exported.session.id == "s1" and len(exported.messages) == 1
    assert exported.messages[0].as_wire_row()["content"] == "hello"
    assert exported.session.as_dict()["id"] == "s1"
    assert maint.export_session(SessionId("missing")) is None
    lineage = maint.export_session_lineage(SessionId("s1"))
    assert lineage is not None and lineage.lineage_session_ids == ("s1",)
    assert [e.session.id for e in maint.export_all()] == ["s1"]
    assert maint.assert_export_safe(SessionId("s1"), 5) == 1
    assert maint.assert_export_safe(SessionId("s1"), 0) == 0
    handle.messages.append(SessionId("s1"), NewMessage(role="assistant", content="world"))
    with pytest.raises(ExportTooLarge):
        maint.assert_export_safe(SessionId("s1"), 1)
    payload = [{**exported.session.as_dict(), "id": "s2",
                "messages": [m.as_wire_row() for m in exported.messages]}]
    imported = maint.import_sessions(payload)
    assert imported.ok and imported.imported_ids == ("s2",)
    again = maint.import_sessions(payload)
    assert again.ok and again.skipped_ids == ("s2",)
    origin = ForeignOrigin(tool="foreign-tool", path="/tmp/x.json", foreign_session_id="fx1")
    assert maint.find_foreign_import(origin) is None
    foreign = maint.import_foreign_history(
        origin, [ForeignTurn(role="user", content="hi"), ForeignTurn(role="assistant", content="yo")],
        title="Foreign", cwd=None, profile="default")
    assert not foreign.already_imported
    assert maint.find_foreign_import(origin) == foreign.session_id
    repeat = maint.import_foreign_history(
        origin, [ForeignTurn(role="user", content="hi")], title="Foreign", cwd=None, profile="default")
    assert repeat.already_imported and repeat.session_id == foreign.session_id
    maint.register_backend_heartbeat(backend_id="b1", pid=123, started_at=time.time())
    assert maint.clear_backend_heartbeat("b1") is True
    assert maint.clear_backend_heartbeat("b1") is False
    assert maint.session_projection_revision() is None
    digest = maint.session_projection_digest()
    assert digest is not None and "project_id" in digest[0] and len(digest[1]) == 16
    assert maint.retained_tree_is_live(str(tmp_path)) is True
    assert maint.retained_tree_is_live(str(tmp_path), pending_only=True) is False
    served = maint.tree_served_sessions(str(tmp_path))
    assert served.served is True
    idle = maint.list_idle_archive_candidates(0)
    assert "s1" in idle
    assert maint.auto_archive_lineage(SessionId("s1")) is True
    assert maint.list_idle_archive_candidates(-1) == ()


def test_search_index_layout_and_declared_schema_probe(handle):
    maint = handle.maintenance
    layout = maint.search_index_layout()
    assert layout.drift == ()
    assert layout.legacy_inline is False
    assert layout.rebuild_interrupted is False
    assert maint.probe_declared_schema() is None
