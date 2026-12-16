"""Behavior-contract tests for the profile-identity repository (sync 3a-4)."""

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


def test_rekey_and_purge_profile(home):
    from persistence.housekeeping.profile_identity import (
        ProfileIdentityRepository, profile_namespace,
    )

    assert profile_namespace(" work ") == "agent:work:"
    with _handle(home) as handle:
        handle.create_session("s1", "cli", profile_name="work",
                              session_key="agent:work:main")
        repo = handle.profile_identity
        assert isinstance(repo, ProfileIdentityRepository)
        counts = repo.rekey_profile("work", "play")
        assert counts.sessions_profile_name == 1
        assert counts.sessions_session_key == 1
        assert counts.as_dict()["sessions_profile_name"] == 1
        row = handle.get_session("s1")
        assert row["profile_name"] == "play"
        assert row["session_key"] == "agent:play:main"
        # Idempotent; empty/equal names touch nothing.
        assert repo.rekey_profile("work", "play").sessions_profile_name == 0
        assert repo.rekey_profile("", "x").as_dict() == {}
        assert repo.rekey_profile("play", "play").as_dict() == {}
        purge = repo.purge_profile("play")
        assert purge.as_dict()  # facets the store has are present
        assert repo.purge_profile("").as_dict() == {}
        # Sessions are never touched by purge.
        assert handle.get_session("s1") is not None
