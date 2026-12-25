"""Tests for scripts/termux/publish_flat_apt.py -- fake gh, no network."""

import io
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "termux"))

import publish_flat_apt


class FakeGh:
    def __init__(self, assets=(), release_exists=True, digests=None):
        self.assets = list(assets)
        self.digests = digests or {}
        self.release_exists = release_exists
        self.calls = []

    def __call__(self, cmd, capture_output=True, text=True):
        self.calls.append(cmd)
        joined = " ".join(cmd)
        if "release view" in joined and "--json" not in cmd:
            return subprocess.CompletedProcess(cmd, 0 if self.release_exists else 1,
                                               "", "" if self.release_exists else "not found")
        if "release create" in joined:
            self.release_exists = True
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if "--json" in cmd:
            lines = [f"{name}\tsha256:{self.digests[name]}" if name in self.digests
                     else name for name in self.assets]
            return subprocess.CompletedProcess(cmd, 0, "\n".join(lines), "")
        if "release upload" in joined:
            name = Path(cmd[4]).name
            if name not in self.assets:
                self.assets.append(name)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if "delete-asset" in joined:
            self.assets.remove(cmd[4])
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(cmd)


def _flat(tmp_path, signed=True):
    apt = tmp_path / "apt"
    apt.mkdir(parents=True)
    (apt / "thor-agent_1.2.3_aarch64.deb").write_bytes(b"deb bytes")
    for name in ("Packages", "Packages.gz", "Release"):
        (apt / name).write_bytes(f"{name} bytes".encode())
    if signed:
        for name in ("InRelease", "Release.gpg", "key.asc"):
            (apt / name).write_bytes(f"{name} bytes".encode())
    return apt


def _opener_for(apt):
    def opener(url, timeout=60):
        return io.BytesIO((apt / url.rsplit("/", 1)[1]).read_bytes())
    return opener


def test_upload_order_deb_first_inrelease_last_and_stale_deb_deleted(tmp_path):
    apt = _flat(tmp_path)
    gh = FakeGh(assets=["thor-agent_1.2.2_aarch64.deb", "Packages", "InRelease"])
    base = publish_flat_apt.publish_flat_apt(
        apt, "stable", repo="thor726/Thor-agent", runner=gh,
        opener=_opener_for(apt))
    assert base == "https://github.com/thor726/Thor-agent/releases/download/apt-stable"
    uploads = [Path(c[4]).name for c in gh.calls if "upload" in c]
    assert uploads == ["thor-agent_1.2.3_aarch64.deb", "key.asc", "Packages.gz",
                       "Packages", "Release.gpg", "Release", "InRelease"]
    deletes = [c[4] for c in gh.calls if "delete-asset" in c]
    assert deletes == ["thor-agent_1.2.2_aarch64.deb"]
    assert "thor-agent_1.2.3_aarch64.deb" in gh.assets


def test_creates_prerelease_channel_when_missing(tmp_path):
    apt = _flat(tmp_path, signed=False)
    gh = FakeGh(release_exists=False)
    publish_flat_apt.publish_flat_apt(
        apt, "canary", repo="thor726/Thor-agent", runner=gh,
        opener=_opener_for(apt))
    create = next(c for c in gh.calls if "create" in c)
    assert "apt-canary" in create and "--prerelease" in create
    uploads = [Path(c[4]).name for c in gh.calls if "upload" in c]
    assert uploads[-1] == "Release"  # unsigned: no InRelease to point with


def test_deb_only_uploads_no_indexes_and_deletes_nothing(tmp_path):
    apt = _flat(tmp_path)
    gh = FakeGh(assets=["thor-agent_1.2.2_aarch64.deb"])
    publish_flat_apt.publish_flat_apt(
        apt, "stable", repo="thor726/Thor-agent", deb_only=True, runner=gh,
        opener=_opener_for(apt))
    assert [Path(c[4]).name for c in gh.calls if "upload" in c] == [
        "thor-agent_1.2.3_aarch64.deb"]
    assert not any("delete-asset" in c for c in gh.calls)


def test_identical_assets_are_not_reuploaded(tmp_path):
    import hashlib

    apt = _flat(tmp_path)
    digests = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
               for p in apt.iterdir()}
    gh = FakeGh(assets=sorted(digests), digests=digests)
    publish_flat_apt.publish_flat_apt(
        apt, "stable", repo="thor726/Thor-agent", runner=gh,
        opener=_opener_for(apt))
    assert not any("upload" in c for c in gh.calls)
    assert not any("delete-asset" in c for c in gh.calls)


def test_signed_without_key_and_missing_index_are_refused(tmp_path):
    apt = _flat(tmp_path)
    (apt / "key.asc").unlink()
    with pytest.raises(ValueError, match="key.asc"):
        publish_flat_apt.publish_flat_apt(apt, "stable", runner=FakeGh())
    apt2 = _flat(tmp_path / "second")
    (apt2 / "Packages").unlink()
    with pytest.raises(ValueError, match="missing"):
        publish_flat_apt.publish_flat_apt(apt2, "stable", runner=FakeGh())
    with pytest.raises(ValueError, match="unknown APT channel"):
        publish_flat_apt.publish_flat_apt(apt, "nightly", runner=FakeGh())
