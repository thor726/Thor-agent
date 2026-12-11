"""Verify load_transcript returns SQLite messages without any JSONL file."""


from gateway.session import SessionStore
from gateway.config import GatewayConfig


def test_load_transcript_returns_db_messages_when_no_jsonl(tmp_path, monkeypatch):
    """Reading a transcript must work from SQLite alone — no JSONL fallback needed.

    Pin DEFAULT_DB_PATH to tmp_path so this test cannot write to the real
    ~/.thor/state.db. (DEFAULT_DB_PATH is a module-level constant computed
    at thor_state import time, before pytest's THOR_HOME monkeypatch
    fires — the autouse fixture's THOR_HOME override doesn't help here.)
    """
    from persistence.sqlite.state import session_db as thor_state
    monkeypatch.setattr(thor_state, "DEFAULT_DB_PATH", tmp_path / "state.db")

    config = GatewayConfig()
    store = SessionStore(sessions_dir=tmp_path, config=config)

    sid = "test-session-db-only"
    store._db.create_session(session_id=sid, source="test")
    store.append_to_transcript(sid, {"role": "user", "content": "hello", "timestamp": 1.0})
    store.append_to_transcript(sid, {"role": "assistant", "content": "world", "timestamp": 2.0})

    history = store.load_transcript(sid)
    assert len(history) == 2
    assert history[0]["content"] == "hello"
    assert history[1]["content"] == "world"
