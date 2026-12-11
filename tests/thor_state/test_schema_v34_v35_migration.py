"""Schema v34/v35 (sync 3a-0): project_id column + two data backfills.

v34 adopts markerless subagent rows a user asked to hand off (``_chat_adopted``);
v35 re-binds a continued subagent's ``_delegate_from`` to the row's own parent.
``sessions.project_id`` is the explicit tri-state project membership
(NULL=infer, ""=detached, "<id>"=assigned); this slice only lands the column
and its index — no reader/writer yet.
"""

from __future__ import annotations

import json

from persistence.sqlite.state.session_db import SessionDB
from persistence.sqlite.state.common import SCHEMA_VERSION


def _config(db: SessionDB, session_id: str) -> dict:
    raw = db._conn.execute("SELECT model_config FROM sessions WHERE id = ?", (session_id,)).fetchone()[0]
    return json.loads(raw) if raw else {}


def _columns(db: SessionDB) -> list[str]:
    return [row[1] for row in db._conn.execute("PRAGMA table_info(sessions)")]


def test_fresh_db_is_v35_with_project_id(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    try:
        assert SCHEMA_VERSION == 35
        assert db._conn.execute("SELECT version FROM schema_version").fetchone()[0] == 35
        cols = _columns(db)
        assert cols[cols.index("prompt_cache_clock") + 1] == "project_id"
        assert db._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_sessions_project_id'"
        ).fetchone()
    finally:
        db.close()


def test_v33_db_migrates_clean_and_keeps_data(tmp_path):
    db_path = tmp_path / "state.db"
    old = SessionDB(db_path=db_path)
    old.create_session("chat", source="cli")
    old._conn.execute("UPDATE sessions SET title = 'keep me' WHERE id = 'chat'")
    old.append_message("chat", "user", "hello from v33")
    old._conn.commit()
    # Rewind to the exact v33 shape: no project_id column/index, version 33.
    old._conn.execute("DROP INDEX IF EXISTS idx_sessions_project_id")
    if "project_id" in _columns(old):
        old._conn.execute("ALTER TABLE sessions DROP COLUMN project_id")
    old._conn.execute("UPDATE schema_version SET version = 33")
    old._conn.commit()
    old.close()

    migrated = SessionDB(db_path=db_path)
    try:
        assert migrated._conn.execute("SELECT version FROM schema_version").fetchone()[0] == 35
        assert "project_id" in _columns(migrated)
        row = migrated._conn.execute(
            "SELECT title, project_id FROM sessions WHERE id = 'chat'").fetchone()
        assert tuple(row) == ("keep me", None)  # NULL = infer, the pre-column meaning
        assert migrated._conn.execute(
            "SELECT content FROM messages WHERE session_id = 'chat'").fetchone()[0] == "hello from v33"
        assert migrated._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_sessions_project_id'"
        ).fetchone()
    finally:
        migrated.close()


def test_v34_adopts_handed_off_markerless_subagent_rows_only(tmp_path):
    db_path = tmp_path / "state.db"
    old = SessionDB(db_path=db_path)
    for sid in ("handed", "no-handoff", "not-subagent", "closed", "closed-cont", "bad"):
        old.create_session(sid, source="telegram")
    old._conn.execute(
        "UPDATE sessions SET created_source='subagent', handoff_state='completed' WHERE id='handed'")
    old._conn.execute("UPDATE sessions SET created_source='subagent' WHERE id='no-handoff'")
    old._conn.execute(
        "UPDATE sessions SET created_source='cli', handoff_state='completed' WHERE id='not-subagent'")
    # A compression-closed handed-off row with a live continuation is not adopted:
    # recovery would reopen it and clear the end_reason linking the two.
    old._conn.execute(
        "UPDATE sessions SET created_source='subagent', handoff_state='failed', "
        "end_reason='compression' WHERE id='closed'")
    old._conn.execute("UPDATE sessions SET parent_session_id='closed' WHERE id='closed-cont'")
    old._conn.execute(
        "UPDATE sessions SET created_source='subagent', handoff_state='pending', "
        "model_config='{not json' WHERE id='bad'")
    old._conn.execute("UPDATE schema_version SET version = 33")
    old._conn.commit()
    old.close()

    migrated = SessionDB(db_path=db_path)
    try:
        assert _config(migrated, "handed").get("_chat_adopted") is True
        for sid in ("no-handoff", "not-subagent", "closed"):
            assert "_chat_adopted" not in _config(migrated, sid), sid
        raw_bad = migrated._conn.execute(
            "SELECT model_config FROM sessions WHERE id='bad'").fetchone()[0]
        assert raw_bad == "{not json"
    finally:
        migrated.close()


def test_v35_rebinds_continued_subagent_marker_to_own_parent(tmp_path):
    db_path = tmp_path / "state.db"
    old = SessionDB(db_path=db_path)
    old.create_session("ancestor", source="cli")
    old.create_session("worker", source="subagent", parent_session_id="ancestor",
                       model_config={"_delegate_from": "ancestor", "_subagent_id": "sa-worker"})
    # A continue stamped the ancestor over the child's own marker.
    old.create_session("child", source="subagent", parent_session_id="worker",
                       model_config={"_delegate_from": "ancestor", "_subagent_id": "sa-child"})
    # The worker's own compression continuation copies its marker and must keep it.
    old.end_session("worker", "compression")
    old.create_session("worker-cont", source="subagent", parent_session_id="worker",
                       model_config={"_delegate_from": "ancestor", "_subagent_id": "sa-worker"})
    old._conn.execute("UPDATE schema_version SET version = 34")
    old._conn.commit()
    old.close()

    migrated = SessionDB(db_path=db_path)
    try:
        assert _config(migrated, "child")["_delegate_from"] == "worker"
        assert _config(migrated, "worker-cont")["_delegate_from"] == "ancestor"
        assert _config(migrated, "worker")["_delegate_from"] == "ancestor"
    finally:
        migrated.close()
