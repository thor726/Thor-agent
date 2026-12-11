"""Behavior-contract tests for the state_meta repository (sync 3a-4).

``handle.state_meta`` is the typed ``StateMetaRepository`` over the bound
``SessionDB``: same rows ``get_meta``/``set_meta`` serve, plus the contract's
compare-and-set ``replace``, literal-prefix listing and empty-key refusals.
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


def test_state_meta_round_trip_and_shared_rows(home):
    from persistence.housekeeping.state_meta import StateMetaEntry, StateMetaRepository

    with _handle(home) as handle:
        repo = handle.state_meta
        assert isinstance(repo, StateMetaRepository)
        assert repo.get("missing") is None
        repo.set("loop:s1", "one")
        repo.set("loop:s1", "two")
        assert repo.get("loop:s1") == "two"
        # Same rows the dict-shape surface serves.
        assert handle.get_meta("loop:s1") == "two"
        handle.set_meta("goal:s1", "g")
        assert repo.get("goal:s1") == "g"
        assert repo.list_prefix("loop:") == (StateMetaEntry("loop:s1", "two"),)


def test_state_meta_replace_is_compare_and_set(home):
    with _handle(home) as handle:
        repo = handle.state_meta
        assert repo.replace("k", "expected", "v") is False  # never set
        repo.set("k", "expected")
        assert repo.replace("k", "other", "v") is False
        assert repo.get("k") == "expected"
        assert repo.replace("k", "expected", "v") is True
        assert repo.get("k") == "v"


def test_state_meta_prefix_listing_is_literal_and_case_folding(home):
    with _handle(home) as handle:
        repo = handle.state_meta
        repo.set("loop:a%b", "1")
        repo.set("loop:axb", "2")
        repo.set("LOOP:c", "3")
        repo.set("goal:a", "4")
        entries = repo.list_prefix("loop:a%")
        assert [(e.key, e.value) for e in entries] == [("loop:a%b", "1")]
        keys = [e.key for e in repo.list_prefix("loop:")]
        assert keys == ["loop:a%b", "loop:axb", "LOOP:c"]  # first-stored order
        assert repo.list_prefix("nope:") == ()


def test_state_meta_empty_key_and_prefix_refuse(home):
    with _handle(home) as handle:
        repo = handle.state_meta
        for call in (
            lambda: repo.get(""),
            lambda: repo.set("", "v"),
            lambda: repo.replace("", "a", "b"),
            lambda: repo.list_prefix(""),
        ):
            with pytest.raises(ValueError):
                call()


def test_state_meta_read_only_reader(home):
    from persistence.core.errors import PermanentStoreError
    from persistence_assembly import open_persistence_reader

    with _handle(home) as handle:
        handle.state_meta.set("k", "v")
    with open_persistence_reader(home) as reader:
        assert reader.state_meta.get("k") == "v"
        with pytest.raises(PermanentStoreError):
            reader.state_meta.set("k", "w")
        assert reader.state_meta.get("k") == "v"
