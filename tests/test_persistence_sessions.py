"""Behavior-contract tests for the sessions repository (sync 3a-4).

``handle.sessions`` is the typed ``SessionRepository`` over the bound
``SessionDB``; records carry the upstream behaviour (row projection,
title conflicts, retirement, archive outcome, project membership).
"""

from __future__ import annotations

import sqlite3

import pytest


@pytest.fixture
def home(tmp_path):
    target = tmp_path / "profile-home"
    target.mkdir()
    return target


def _handle(home):
    from persistence_assembly import open_persistence, profile_scope

    return open_persistence(profile_scope(home=home), eager=True)


def test_create_get_record_and_project_id(home):
    from persistence.conversation.sessions import NewSession, SessionRepository
    from persistence.core.identity import SessionId

    with _handle(home) as handle:
        repo = handle.sessions
        assert isinstance(repo, SessionRepository)
        sid = repo.create(NewSession(session_id=SessionId("s1"), source="cli", model="m1",
                                     model_config={"k": 1}))
        assert sid == "s1"
        record = repo.get(SessionId("s1"))
        assert record is not None
        assert record.source == "cli" and record.model == "m1"
        assert record.model_config == {"k": 1}
        assert record.project_id is None
        assert repo.get(SessionId("missing")) is None
        # Explicit tri-state project membership (schema v35) reads back.
        conn = sqlite3.connect(home / "state.db")
        conn.execute("UPDATE sessions SET project_id = 'proj-1' WHERE id = 's1'")
        conn.commit()
        conn.close()
        record = repo.get(SessionId("s1"))
        assert record.project_id == "proj-1"
        assert record.as_session_row()["project_id"] == "proj-1"
        assert repo.resolve_id("s1") == "s1"
        assert repo.count_sessions() == 1
        assert repo.count_at_least(1) is True


def test_titles_and_conflict(home):
    from persistence.conversation.sessions import NewSession, TitleConflict, TitleSource
    from persistence.core.identity import SessionId

    with _handle(home) as handle:
        repo = handle.sessions
        repo.create(NewSession(session_id=SessionId("a"), source="cli"))
        repo.create(NewSession(session_id=SessionId("b"), source="cli"))
        assert repo.set_title(SessionId("a"), "Alpha") is True
        assert repo.get_title(SessionId("a")) == "Alpha"
        assert repo.get_by_title("Alpha").session_id == "a"
        assert repo.resolve_by_title("Alpha") == "a"
        assert repo.title_holder("Alpha", excluding=SessionId("b")) == "a"
        with pytest.raises(TitleConflict):
            repo.set_title(SessionId("b"), "Alpha")
        assert repo.set_auto_title(SessionId("b"), "Beta", source=TitleSource.LLM) is True
        assert repo.get_title_source(SessionId("b")) is TitleSource.LLM
        assert repo.next_title_in_lineage("Alpha") != "Alpha"


def test_listing_search_and_previews(home):
    from persistence.conversation.sessions import NewSession, SessionQuery, SessionWindow
    from persistence.core.identity import SessionId

    with _handle(home) as handle:
        repo = handle.sessions
        repo.create(NewSession(session_id=SessionId("s1"), source="cli", model="m1"))
        handle.append_message("s1", "user", "hello world preview")
        repo.create(NewSession(session_id=SessionId("s2"), source="gateway"))
        entries = repo.list_sessions(SessionQuery(), SessionWindow(limit=10))
        assert {e.session.session_id for e in entries} == {"s1", "s2"}
        assert repo.previews_for([SessionId("s1")])["s1"]
        assert repo.list_row(SessionId("s1")).source == "cli"
        assert repo.summary(SessionId("s1")).session.session_id == "s1"
        assert [e.session.session_id for e in repo.search_by_id("s1")] == ["s1"]
        assert repo.count_by_source() == {"cli": 1, "gateway": 1}
        assert repo.sessions_in_workspace([SessionId("s1")], "/nonexistent-ws") == frozenset()
        facts = repo.picker_session_facts([SessionId("s1")], [SessionId("s1")], [SessionId("s1")])
        assert "s1" in facts.roots and "s1" in facts.segments
        live = repo.live_listing_facts([SessionId("s1")])
        assert live.rows["s1"].source == "cli"
        assert repo.records_created_surface() is True
        assert repo.first_session_started_at() is not None
        assert repo.longest_session_id() == "s1"


def test_model_config_verbs(home):
    from persistence.conversation.sessions import NewSession
    from persistence.core.identity import SessionId

    with _handle(home) as handle:
        repo = handle.sessions
        repo.create(NewSession(session_id=SessionId("s1"), source="cli",
                               model_config={"onboarding_run": {"x": 1}}))
        repo.patch_model_config(SessionId("s1"), {"y": 2})
        assert repo.get_model_config_value(SessionId("s1"), "y") == 2
        assert repo.session_ids_with_model_config_key("onboarding_run") == ("s1",)
        assert repo.recent_model_config_key_ids("onboarding_run", 5) == ("s1",)
        assert repo.recent_model_config_key_ids("onboarding_run", 0) == ()
        tip = repo.patch_model_config_at_tip(SessionId("s1"), {"z": 3})
        assert tip == "s1" and repo.get_model_config_value(SessionId("s1"), "z") == 3


def test_archive_and_delete_retirement(home, tmp_path):
    from persistence.conversation.sessions import NewSession
    from persistence.core.errors import RetiredSessionError
    from persistence.core.identity import SessionId

    with _handle(home) as handle:
        repo = handle.sessions
        repo.create(NewSession(session_id=SessionId("s1"), source="cli"))
        change = repo.set_archived(SessionId("s1"), True)
        assert change.changed is True and change.archived_ids == ("s1",)
        assert repo.get(SessionId("s1")).archived is True
        removed = repo.delete(SessionId("s1"), media_root=str(tmp_path))
        assert removed == ("s1",)
        assert repo.get(SessionId("s1")) is None
        with pytest.raises(RetiredSessionError):
            repo.create(NewSession(session_id=SessionId("s1"), source="cli"))
        assert repo.delete(SessionId("s1"), media_root=str(tmp_path)) == ()


def test_create_exclusive_and_delete_many(home, tmp_path):
    from persistence.conversation.sessions import SessionExists
    from persistence.core.errors import RetiredSessionError
    from persistence.core.identity import SessionId

    with _handle(home) as handle:
        repo = handle.sessions
        record = repo.create_exclusive(SessionId("x1"), source="cli", title="X One")
        assert record.session_id == "x1" and record.title == "X One"
        with pytest.raises(SessionExists):
            repo.create_exclusive(SessionId("x1"), source="cli")
        repo.create_exclusive(SessionId("x2"), source="cli")
        outcome = repo.delete_many([SessionId("x1"), SessionId("x2"), SessionId("nope")],
                                   media_root=str(tmp_path))
        assert outcome.deleted == 2
        assert set(outcome.removed_ids) == {"x1", "x2"}
        with pytest.raises(RetiredSessionError):
            repo.create_exclusive(SessionId("x1"), source="cli")


def test_delete_empty_keeps_pinned(home, tmp_path):
    from persistence.conversation.sessions import NewSession
    from persistence.core.identity import SessionId

    with _handle(home) as handle:
        repo = handle.sessions
        for sid in ("e1", "e2"):
            repo.create(NewSession(session_id=SessionId(sid), source="cli"))
            repo.end(SessionId(sid), "done")
        assert repo.set_pinned(SessionId("e2"), True) is True
        assert repo.count_empty() == 1
        removed = repo.delete_empty(media_root=str(tmp_path))
        assert removed == ("e1",)
        assert repo.get(SessionId("e2")) is not None


def test_record_validation():
    from persistence.conversation.sessions import NewSession, SessionLineageKind, SessionWindow
    from persistence.core.identity import SessionId

    with pytest.raises(ValueError):
        NewSession(session_id=SessionId(""), source="cli")
    with pytest.raises(ValueError):
        NewSession(session_id=SessionId("s"), source="cli",
                   lineage_kind=SessionLineageKind.BRANCH)
    with pytest.raises(ValueError):
        SessionWindow(limit=-1)


def test_find_by_origin(home):
    from persistence.conversation.sessions import NewSession
    from persistence.core.identity import SessionId

    with _handle(home) as handle:
        handle.sessions.create(NewSession(
            session_id=SessionId("origin-1"), source="telegram",
            session_key="agent:main:telegram:dm:1", chat_id="42", thread_id="1"))
        assert handle.sessions.find_by_origin(
            platform="telegram", chat_id="42", thread_id="1") == "origin-1"
        assert handle.sessions.find_by_origin(
            platform="telegram", chat_id="99", thread_id="1") is None
