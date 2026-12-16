"""Behavior-contract tests for the search repository (sync 3a-4).

``handle.search`` is the typed ``SessionSearch`` over the bound ``SessionDB``:
hits as ``SearchHit`` records, the contract filters (including
``session_ids``/``compacted_in_session``) applied inside the store query, and
the index-recovery verbs.
"""

from __future__ import annotations

import pytest


@pytest.fixture
def home(tmp_path):
    target = tmp_path / "profile-home"
    target.mkdir()
    return target


def _handle(home):
    from persistence_assembly import open_persistence, profile_scope

    return open_persistence(profile_scope(home=home), eager=True)


def _seed(handle):
    handle.create_session("s1", "cli")
    handle.create_session("s2", "cli")
    handle.append_message("s1", "user", "the quick brown fox")
    handle.append_message("s1", "assistant", "a lazy dog sleeps")
    handle.append_message("s2", "user", "quick silver lining")


def test_search_hits_are_records_matching_dict_shape(home):
    from persistence.conversation.search import SearchHit, SessionSearch

    with _handle(home) as handle:
        _seed(handle)
        repo = handle.search
        assert isinstance(repo, SessionSearch)
        hits = repo.search_messages("quick")
        assert hits and all(isinstance(hit, SearchHit) for hit in hits)
        assert {str(hit.session_id) for hit in hits} == {"s1", "s2"}
        assert all(hit.message_id is not None and hit.snippet for hit in hits)
        assert all(hit.context for hit in hits)
        dict_ids = {row["id"] for row in handle.search_messages("quick")}
        assert {int(hit.message_id) for hit in hits} == dict_ids
        assert repo.search_messages("nonexistentterm") == ()
        assert repo.search_messages("  ") == ()


def test_search_session_ids_and_projection(home):
    with _handle(home) as handle:
        _seed(handle)
        repo = handle.search
        hits = repo.search_messages("quick", session_ids=["s2"])
        assert [str(hit.session_id) for hit in hits] == ["s2"]
        assert repo.search_messages("quick", session_ids=[]) == ()
        projected = repo.search_messages("quick", fields=["id", "session_id"])
        assert projected and all(hit.snippet is None and hit.context == () for hit in projected)
        with pytest.raises(TypeError):
            repo.search_messages("quick", fields="id")
        with pytest.raises(ValueError):
            repo.search_messages("quick", fields=["nope"])


def test_search_compacted_in_session(home):
    with _handle(home) as handle:
        _seed(handle)
        db = handle.session_db
        with db._lock:
            db._conn.execute(
                "UPDATE messages SET active=0, compacted=1 WHERE session_id='s1' AND role='user'")
            db._conn.commit()
        repo = handle.search
        hits = repo.search_messages("quick", compacted_in_session="s1")
        assert [str(hit.session_id) for hit in hits] == ["s1"]
        assert repo.search_messages("quick", compacted_in_session="s2") == ()


def test_search_any_term_and_index_verbs(home):
    with _handle(home) as handle:
        _seed(handle)
        repo = handle.search
        assert handle.capabilities.full_text_search is True
        assert handle.capabilities.substring_search is True
        relaxed = repo.any_term_query("quick brown")
        assert relaxed is not None and "OR" in relaxed
        assert repo.any_term_query("quick") is None
        assert repo.search_index_rebuild_status() is None
        assert repo.retry_deferred_search_recovery() is False
        assert repo.rebuild_search_index() >= 1
        assert repo.search_messages("quick")
