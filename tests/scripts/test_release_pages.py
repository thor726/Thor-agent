# tests/scripts/test_release_pages.py — contract tests for the GitHub Pages
# release transport (Fase 2 of the R2 -> GitHub migration). The publisher
# writes into a local thor-agent-releases worktree; no network is touched.

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.releases import pages
from scripts.releases.channels import ChannelConflict
from scripts.releases.pages import PagesChannelStore


@pytest.fixture(autouse=True)
def _clean_pages_env(monkeypatch):
    for name in ("THOR_PAGES_PUBLIC_URL", "PAGES_REPO_DIR", "PAGES_DISPOSABLE_RUN",
                 "GITHUB_REPOSITORY_ID"):
        monkeypatch.delenv(name, raising=False)


def test_public_base_url_defaults_to_the_pages_host(monkeypatch):
    assert pages.public_base_url() == "https://thor726.github.io/thor-agent-releases"
    assert pages.public_base_url("https://example.test/base/") == "https://example.test/base"


def test_put_writes_into_worktree_and_refuses_immutable_overwrite(tmp_path):
    source = tmp_path / "stable.json"
    source.write_bytes(b'{"head":null}\n')
    worktree = tmp_path / "releases-repo"
    pages.put(tag="", key="releases/channels/stable.json", file=str(source),
              key_is_full=True, immutable=True, repo_dir=worktree)
    written = worktree / "releases" / "channels" / "stable.json"
    assert written.read_bytes() == b'{"head":null}\n'

    # Identical bytes are an idempotent retry; different bytes are refused.
    pages.put(tag="", key="releases/channels/stable.json", file=str(source),
              key_is_full=True, immutable=True, repo_dir=worktree)
    source.write_bytes(b'{"head":"other"}\n')
    with pytest.raises(ValueError, match="immutable"):
        pages.put(tag="", key="releases/channels/stable.json", file=str(source),
                  key_is_full=True, immutable=True, repo_dir=worktree)
    assert written.read_bytes() == b'{"head":null}\n'


def test_pages_channel_store_roundtrip_and_cas(tmp_path):
    store = PagesChannelStore(tmp_path)
    assert store.get("releases/channels/stable.json") is None
    store.put("releases/channels/stable.json", b'{"revision":1}\n')
    body, etag = store.get("releases/channels/stable.json")
    assert body == b'{"revision":1}\n'

    store.put("releases/channels/stable.json", b'{"revision":2}\n', etag)
    assert store.get("releases/channels/stable.json")[0] == b'{"revision":2}\n'
    with pytest.raises(ChannelConflict):
        store.put("releases/channels/stable.json", b'{"revision":3}\n', etag)
    assert store.keys("releases/channels/") == ["releases/channels/stable.json"]


def test_wait_public_bytes_polls_until_the_deploy_lands(monkeypatch):
    import urllib.request

    bodies = [b"stale", b"stale", b"fresh"]

    class _Response:
        def __init__(self, body):
            self._body = body

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return self._body

    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda url, timeout=60: _Response(bodies.pop(0)))
    found = pages.wait_public_bytes("https://example.test/x", lambda b: b == b"fresh",
                                    tries=5, delay_s=0)
    assert found == b"fresh"
    assert bodies == []


def test_wait_public_bytes_gives_up_after_the_budget(monkeypatch):
    import urllib.request

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b"never"

    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda url, timeout=60: _Response())
    with pytest.raises(ValueError, match="not visible"):
        pages.wait_public_bytes("https://example.test/x", lambda b: b == b"fresh",
                                tries=2, delay_s=0)


def test_channel_store_requires_the_pages_worktree(tmp_path, monkeypatch):
    from scripts.releases import channels
    from thor_cli.release_channels import ChannelError

    monkeypatch.setenv("PAGES_REPO_DIR", str(tmp_path))
    assert isinstance(channels.channel_store(), PagesChannelStore)

    monkeypatch.delenv("PAGES_REPO_DIR")
    with pytest.raises(ChannelError, match="PAGES_REPO_DIR"):
        channels.channel_store()


def test_put_without_a_worktree_is_a_clear_error(tmp_path, monkeypatch):
    source = tmp_path / "stable.json"
    source.write_bytes(b"{}\n")
    with pytest.raises(ValueError, match="PAGES_REPO_DIR"):
        pages.put(tag="", key="releases/channels/stable.json", file=str(source), key_is_full=True)


def test_publish_worktree_commit_carries_explicit_git_identity(tmp_path, monkeypatch):
    # Regression test for the canary failure (run 47982121418): publish_worktree
    # ran a bare `git commit` with no user.name/user.email, so the commit died
    # with exit 128 ("Author identity unknown") in a fresh worktree. The commit
    # must carry the explicit release identity, like stable.py does.
    import subprocess

    calls = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        if "diff" in argv:
            return subprocess.CompletedProcess(argv, 1)  # something staged
        if "rev-parse" in argv:
            return subprocess.CompletedProcess(argv, 0, stdout="abc123def\n")
        return subprocess.CompletedProcess(argv, 0)

    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(subprocess, "run", fake_run)
    sha = pages.publish_worktree(tmp_path, "darwin publish updater feed")
    assert sha == "abc123def"
    commit_calls = [c for c in calls if "commit" in c]
    assert len(commit_calls) == 1
    commit = commit_calls[0]
    assert commit[1:5] == ["-c", "user.name=Thor Release Automation",
                           "-c", "user.email=release-bot@users.noreply.github.com"]
    assert commit.index("commit") > 4  # identity flags precede the subcommand


def test_publish_worktree_refuses_missing_checkout(tmp_path):
    # Regression (bundled run 52055144640): a workspace clean deleted the
    # Pages host checkout before publish, and the failure surfaced as a
    # bare CalledProcessError with the git stderr swallowed. A worktree
    # without .git must refuse with the reason named.
    import pytest

    with pytest.raises(ValueError, match="not a git checkout"):
        pages.publish_worktree(tmp_path / "pages-host", "publish status page")
