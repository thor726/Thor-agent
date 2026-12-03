"""Stable admission reads the version and the attempt from the attempt ref, not from the checkout.

``main`` carries ``0.0.0`` by design, so comparing the tag against
``pyproject.toml`` would refuse every release. The attempt ref
``rc.<N>-vX.Y.Z`` names the version and the attempt, and the only question
about the commit is whether it is on ``main``.
"""
import json
import subprocess

import pytest


SSH_SIGNATURE = """-----BEGIN SSH SIGNATURE-----
U1NIU0lHAAAAAQAAADMAAAALc3NoLWVkMjU1MTkAAAAggv7kgN4gq9ilCWVWxT+yhG7bsr
I9MDkVe9kzlnz6azsAAAADZ2l0AAAAAAAAAAZzaGE1MTIAAABTAAAAC3NzaC1lZDI1NTE5
AAAAQEpfHRbnoIdqp6f7VhHqY66Im8aoqVRR8z+VchVeNSWOVEOlM7jM7QzMcvNLeE+B3V
yR4zgvmhXTUJgyPe+zMgM=
-----END SSH SIGNATURE-----"""


def test_admission_reads_the_version_and_attempt_from_the_attempt_ref():
    from scripts.releases.stable import admit_claim

    commit = "a" * 40
    admitted = admit_claim("rc.2-v0.21.5", commit, on_main=lambda sha: sha == commit)

    assert admitted == {
        "claim_tag": "rc.2-v0.21.5", "tag": "v0.21.5",
        "version": "0.21.5", "attempt": 2, "commit": commit,
    }


def test_admission_refuses_a_claim_for_a_commit_off_main():
    from scripts.releases.stable import admit_claim

    with pytest.raises(ValueError, match="not on main or a release/"):
        admit_claim("rc.1-v0.21.5", "b" * 40, on_main=lambda _sha: False)


@pytest.mark.parametrize("tag", ["v0.21.5", "v0.21.5-rc", "abandoned-rc.1-v0.21.5"])
def test_admission_refuses_a_tag_that_is_not_an_attempt_ref(tag):
    from scripts.releases.stable import admit_claim

    with pytest.raises(ValueError, match="not a claim tag"):
        admit_claim(tag, "a" * 40, on_main=lambda _sha: True)


def test_a_signed_claim_tag_is_read_through_the_jobs_own_git_read(tmp_path, monkeypatch):
    """The job reads a claim with ``git tag -l --format=%(contents)``, and a
    signed tag appends its armor to that message. The reader has to parse the
    record before the armor, or every signed claim fails admission."""
    from scripts.releases.stable import _claim_metadata

    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "absent-config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    record = {"schema": 1, "version": "0.21.5", "attempt": 19, "commit": "3" * 40,
              "autopublish": False, "skipBundles": False, "skipTests": True,
              "claimEpoch": 1790701941}
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)

    git("init", "-q", "-b", "main")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    git("commit", "--allow-empty", "-qm", "fixture")
    git("tag", "-a", "rc.19-v0.21.5", "-m",
        json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n" + SSH_SIGNATURE)

    raw = subprocess.check_output(
        ["git", "tag", "-l", "rc.19-v0.21.5", "--format=%(contents)"], cwd=repo, text=True).strip()
    assert "-----BEGIN SSH SIGNATURE-----" in raw
    with pytest.raises(json.JSONDecodeError):  # the shape that failed admission
        json.loads(raw)
    # The record predates lanes: skipTests=true reads as the build lanes alone.
    assert _claim_metadata(raw, version="0.21.5", attempt=19, commit="3" * 40) == {
        **record, "lanes": frozenset({"docker", "windows", "windows-store", "macos-arm64"})}


def test_claim_release_is_found_through_the_releases_list_not_by_tag():
    """The by-tag endpoint never returns a draft (rc.9: admit failed with
    "release not found" on the same runner image where rc.8 passed), so the
    lookup matches tag_name in the releases list, which always returns drafts."""
    from scripts.releases.stable import _find_claim_release

    seen = []

    def run(argv):
        seen.append(argv)
        return json.dumps([
            {"databaseId": 1, "tagName": "v0.23.5", "isDraft": False, "isPrerelease": False},
            {"databaseId": 466129153, "tagName": "rc.9-v0.23.6", "isDraft": True, "isPrerelease": False},
            {"databaseId": 2, "tagName": "v0.23.5+canary.20261201T091122Z", "isDraft": True, "isPrerelease": False},
        ])

    release = _find_claim_release("thor726/Thor-agent", "rc.9-v0.23.6", run=run)
    assert release == {"databaseId": 466129153, "tagName": "rc.9-v0.23.6",
                       "isDraft": True, "isPrerelease": False}
    assert len(seen) == 1
    assert "releases/tags" not in " ".join(seen[0])
    assert "repos/thor726/Thor-agent/releases" in " ".join(seen[0])


def test_claim_release_is_missing_when_no_draft_owns_the_tag():
    from scripts.releases.stable import _find_claim_release

    seen = []

    def run(argv):
        seen.append(argv)
        return json.dumps([
            {"databaseId": 1, "tagName": "v0.23.5", "isDraft": False, "isPrerelease": False},
        ])

    with pytest.raises(ValueError, match="must already own one non-prerelease draft"):
        _find_claim_release("thor726/Thor-agent", "rc.9-v0.23.6", run=run)
    # admit() runs in a CI job that starts well after the cut, past the
    # list-indexing window, so the default lookup stays single-shot.
    assert len(seen) == 1


def test_claim_release_retries_while_list_indexing_lags_behind_the_cut():
    """The releases list is eventually indexed: a draft created moments ago
    may be missing from the first reads (rc.11's first cut attempt refused
    on exactly that, with the tag and draft already correct). The lookup
    retries with doubling backoff and finds the draft once it lists."""
    from scripts.releases.stable import _find_claim_release

    draft = {"databaseId": 466129153, "tagName": "rc.11-v0.23.6",
             "isDraft": True, "isPrerelease": False}
    seen, slept = [], []

    def run(argv):
        seen.append(argv)
        # The first two reads predate the draft's list indexing.
        return "[]" if len(seen) < 3 else json.dumps([draft])

    release = _find_claim_release("thor726/Thor-agent", "rc.11-v0.23.6", run=run,
                                  tries=4, delay=5.0, sleep=slept.append)
    assert release == draft
    assert len(seen) == 3
    assert slept == [5.0, 10.0]


def test_claim_release_still_refuses_when_the_draft_never_lists():
    """The retry only waits out list indexing: a draft that never appears
    is still refused, after every lookup attempt."""
    from scripts.releases.stable import _find_claim_release

    seen, slept = [], []

    def run(argv):
        seen.append(argv)
        return "[]"

    with pytest.raises(ValueError, match="must already own one non-prerelease draft"):
        _find_claim_release("thor726/Thor-agent", "rc.11-v0.23.6", run=run,
                            tries=4, delay=5.0, sleep=slept.append)
    assert len(seen) == 4
    assert slept == [5.0, 10.0, 20.0]


def test_claim_release_refuses_a_published_release_for_the_tag():
    from scripts.releases.stable import _find_claim_release

    def run(argv):
        return json.dumps([
            {"databaseId": 1, "tagName": "rc.9-v0.23.6", "isDraft": False, "isPrerelease": False},
        ])

    with pytest.raises(ValueError, match="must already own one non-prerelease draft"):
        _find_claim_release("thor726/Thor-agent", "rc.9-v0.23.6", run=run)
