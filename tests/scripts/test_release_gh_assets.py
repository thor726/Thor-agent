"""GitHub archive transport: keys, immutability, digest-bound downloads."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import zlib
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts.releases import gh_assets


class FakeGh:
    """In-memory `gh` stand-in: releases dict tag -> {asset: bytes}.

    Release ids are allocated in creation order; asset ids derive from
    the (tag, asset) pair so a fresh instance over the same state agrees.
    The by-tag endpoint is not modelled — drafts 404 there in real life
    — listings go through the release list + by-id assets, like the
    production code.
    """

    def __init__(self):
        self.releases = {}
        self._ids = {}

    def _id_for(self, tag):
        if tag not in self._ids:
            self._ids[tag] = 1000 + len(self._ids)
        return self._ids[tag]

    def _tag_for(self, release_id):
        for tag, rid in self._ids.items():
            if rid == release_id:
                return tag
        return None

    def _asset_id(self, tag, name):
        return 10000 + zlib.crc32(f"{tag}/{name}".encode()) % 100000

    def _rows(self, tag):
        return [{"id": self._asset_id(tag, name), "name": name, "size": len(data),
                 "digest": "sha256:" + hashlib.sha256(data).hexdigest()}
                for name, data in self.releases.get(tag, {}).items()]

    def _release_rows(self):
        return [{"id": self._id_for(tag), "tag_name": tag, "draft": True}
                for tag in self.releases]

    def __call__(self, args, capture_output=True, text=True):
        assert args[0] == "gh"
        cmd = args[1:]
        if cmd[:2] == ["release", "view"]:
            ok = cmd[2] in self.releases
            return subprocess.CompletedProcess(args, 0 if ok else 1, "", "" if ok else "not found")
        if cmd[:2] == ["release", "create"]:
            self.releases.setdefault(cmd[2], {})
            return subprocess.CompletedProcess(args, 0, "", "")
        if cmd[:1] == ["api"]:
            if cmd[1:3] == ["--method", "POST"]:
                url = cmd[3]
                name = parse_qs(urlsplit(url).query)["name"][0]
                source = Path(cmd[cmd.index("--input") + 1])
                tag = self._tag_for(int(urlsplit(url).path.split("/releases/")[1].split("/")[0]))
                if name in self.releases.setdefault(tag, {}):
                    return subprocess.CompletedProcess(
                        args, 1, "", "HTTP 422: ReleaseAsset.name already exists")
                self.releases[tag][name] = source.read_bytes()
                return subprocess.CompletedProcess(args, 0, json.dumps({"id": 1, "name": name}), "")
            endpoint = cmd[1]
            if "/releases/assets/" in endpoint:
                asset_id = int(endpoint.rsplit("/", 1)[-1])
                for tag, assets in self.releases.items():
                    for name, data in assets.items():
                        if self._asset_id(tag, name) == asset_id:
                            return subprocess.CompletedProcess(args, 0, data, b"")
                return subprocess.CompletedProcess(args, 1, b"", b"HTTP 404: Not Found")
            if "/releases/tags/" in endpoint:
                tag = endpoint.rsplit("/", 1)[-1]
                return subprocess.CompletedProcess(args, 0, json.dumps(self._rows(tag)), "")
            if "/releases?" in endpoint:
                return subprocess.CompletedProcess(args, 0, json.dumps(self._release_rows()), "")
            if "/assets" in endpoint:
                release_id = int(endpoint.split("/releases/")[1].split("/")[0])
                tag = self._tag_for(release_id)
                return subprocess.CompletedProcess(
                    args, 0, json.dumps(self._rows(tag) if tag else []), "")
        raise AssertionError(f"unexpected gh call: {cmd}")


class RecordingGh:
    """Fake `gh` modelling real CLI naming: an uploaded asset takes the
    name in the upload URL's query string, not the uploaded file's
    basename — archive_inputs stages every input as "input"."""

    def __init__(self):
        self.calls = []
        self.releases = {}  # tag -> {asset name: bytes}
        self._ids = {}

    def _id_for(self, tag):
        if tag not in self._ids:
            self._ids[tag] = 1000 + len(self._ids)
        return self._ids[tag]

    def _tag_for(self, release_id):
        for tag, rid in self._ids.items():
            if rid == release_id:
                return tag
        return None

    def _asset_id(self, tag, name):
        return 10000 + zlib.crc32(f"{tag}/{name}".encode()) % 100000

    def _rows(self, tag):
        return [{"id": self._asset_id(tag, name), "name": name, "size": len(data),
                 "digest": "sha256:" + hashlib.sha256(data).hexdigest()}
                for name, data in self.releases.get(tag, {}).items()]

    def _release_rows(self):
        return [{"id": self._id_for(tag), "tag_name": tag, "draft": True}
                for tag in self.releases]

    def _upload(self, args):
        """Store the POSTed bytes under the upload URL's ?name=."""
        cmd = args[1:]
        url = cmd[3]
        name = parse_qs(urlsplit(url).query)["name"][0]
        source = Path(cmd[cmd.index("--input") + 1])
        release_id = int(urlsplit(url).path.split("/releases/")[1].split("/")[0])
        tag = self._tag_for(release_id)
        if name in self.releases.setdefault(tag, {}):
            return subprocess.CompletedProcess(
                args, 1, "", "HTTP 422: ReleaseAsset.name already exists")
        self.releases[tag][name] = source.read_bytes()
        return subprocess.CompletedProcess(args, 0, json.dumps({"id": 1, "name": name}), "")

    def _delete(self, args):
        cmd = args[1:]
        asset_id = int(cmd[3].rsplit("/", 1)[-1])
        for tag, assets in self.releases.items():
            for name in list(assets):
                if self._asset_id(tag, name) == asset_id:
                    del assets[name]
                    return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 1, "", "HTTP 404: Not Found")

    def __call__(self, args, capture_output=True, text=True):
        assert args[0] == "gh"
        self.calls.append(list(args))
        cmd = args[1:]
        if cmd[:2] == ["release", "view"]:
            ok = cmd[2] in self.releases
            return subprocess.CompletedProcess(args, 0 if ok else 1, "", "" if ok else "not found")
        if cmd[:2] == ["release", "create"]:
            self.releases.setdefault(cmd[2], {})
            return subprocess.CompletedProcess(args, 0, "", "")
        if cmd[:1] == ["api"]:
            if cmd[1:3] == ["--method", "POST"]:
                return self._upload(args)
            if cmd[1:3] == ["--method", "DELETE"]:
                return self._delete(args)
            endpoint = cmd[1]
            if "rate_limit" in endpoint:
                return subprocess.CompletedProcess(args, 1, "", "HTTP 403: API rate limit exceeded")
            if "/releases/tags/" in endpoint:
                tag = endpoint.rsplit("/", 1)[-1]
                return subprocess.CompletedProcess(args, 0, json.dumps(self._rows(tag)), "")
            if "/releases?" in endpoint:
                return subprocess.CompletedProcess(args, 0, json.dumps(self._release_rows()), "")
            if "/assets" in endpoint:
                release_id = int(endpoint.split("/releases/")[1].split("/")[0])
                tag = self._tag_for(release_id)
                return subprocess.CompletedProcess(
                    args, 0, json.dumps(self._rows(tag) if tag else []), "")
        raise AssertionError(f"unexpected gh call: {cmd}")

    def upload_specs(self):
        return [parse_qs(urlsplit(c[4]).query)["name"][0]
                for c in self.calls
                if c[1:3] == ["api", "--method"] and c[3] == "POST"]


def test_put_uploads_under_key_encoded_name_not_source_basename(tmp_path, monkeypatch):
    # Regression (termux-verify run #17): archive_inputs stages every input
    # to a local file named "input", so uploads named after the source file
    # all collided on the asset name "input".
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = RecordingGh()
    source = tmp_path / "input"
    source.write_bytes(b"toolchain bytes")
    key = "upstream/sha256/23871b1702bfd550fb5f901778fd4290ecf2ee034a45a889fbe96d89b188086d"
    gh_assets.put(key, str(source), immutable=True, runner=gh, sleep=lambda _: None)
    (spec,) = gh.upload_specs()
    assert spec == gh_assets.asset_name_for(key)
    assert list(gh.releases["ci-archive"]) == [gh_assets.asset_name_for(key)]


def test_put_two_keys_same_source_name_do_not_collide(tmp_path, monkeypatch):
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = RecordingGh()
    keys = ["upstream/sha256/aaaa", "upstream/sha256/bbbb"]
    for i, key in enumerate(keys):
        source = tmp_path / f"stage{i}" / "input"
        source.parent.mkdir()
        source.write_bytes(f"bytes {i}".encode())
        gh_assets.put(key, str(source), immutable=True, runner=gh, sleep=lambda _: None)
    names = gh.upload_specs()
    assert names == [gh_assets.asset_name_for(k) for k in keys]
    assert set(gh.releases["ci-archive"]) == set(names)


def test_asset_name_roundtrip_and_rejects_ambiguous_keys():
    key = "releases/tag/v1.2.3/ThorBundled-1.2.3-win.msix"
    assert gh_assets.key_for_asset_name(gh_assets.asset_name_for(key)) == key
    with pytest.raises(gh_assets.ArchiveError):
        gh_assets.asset_name_for("releases/tag/v1.2.3/a__b.msix")


def test_put_get_download_and_immutable_refusal(tmp_path, monkeypatch):
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "archive-v1.2.3")
    gh = FakeGh()
    source = tmp_path / "app.msix"
    source.write_bytes(b"package bytes")
    key = "releases/tag/v1.2.3/app.msix"
    gh_assets.put(key, str(source), immutable=True, runner=gh, sleep=lambda _: None)
    gh_assets.put(key, str(source), immutable=True, runner=gh, sleep=lambda _: None)  # idempotent retry
    assert gh_assets.get_bytes(key, runner=gh) == b"package bytes"
    assert gh_assets.get_bytes("releases/tag/v1.2.3/missing.msix", runner=gh) is None
    target = tmp_path / "out" / "app.msix"
    gh_assets.download(key, target, expected_size=13,
                       expected_sha256=hashlib.sha256(b"package bytes").hexdigest(), runner=gh)
    assert target.read_bytes() == b"package bytes"
    source.write_bytes(b"different bytes")
    with pytest.raises(gh_assets.ArchiveError):
        gh_assets.put(key, str(source), immutable=True, runner=gh)
    with pytest.raises(gh_assets.ArchiveError):
        gh_assets.download(key, target, expected_size=13, expected_sha256="0" * 64, runner=gh)


class DraftGh:
    """Fake `gh` for a DRAFT archive release: the by-tag REST endpoint 404s
    (a draft has no tag ref yet), while the release list and the by-id
    assets endpoint see it. Mirrors the real ci-archive draft."""

    def __init__(self, tag, assets):
        self.tag = tag
        self.assets = assets  # asset name -> bytes
        self.uploads = []

    def __call__(self, args, capture_output=True, text=True):
        assert args[0] == "gh"
        cmd = args[1:]
        if cmd[:2] == ["release", "view"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        if cmd[:1] == ["api"]:
            if cmd[1:3] == ["--method", "POST"]:
                url = cmd[3]
                name = parse_qs(urlsplit(url).query)["name"][0]
                source = Path(cmd[cmd.index("--input") + 1])
                self.uploads.append(name)
                self.assets[name] = source.read_bytes()
                return subprocess.CompletedProcess(args, 0, json.dumps({"id": 1, "name": name}), "")
            endpoint = cmd[1]
            if "/releases/tags/" in endpoint:
                return subprocess.CompletedProcess(args, 1, "", "HTTP 404: Not Found")
            if endpoint.rstrip("/").endswith("/releases") or "/releases?" in endpoint:
                listing = [{"id": 42, "tag_name": self.tag, "draft": True}]
                return subprocess.CompletedProcess(args, 0, json.dumps(listing), "")
            if "/releases/42/assets" in endpoint:
                assets = [{"id": index + 1, "name": name, "size": len(data),
                           "digest": "sha256:" + hashlib.sha256(data).hexdigest()}
                          for index, (name, data) in enumerate(self.assets.items())]
                return subprocess.CompletedProcess(args, 0, json.dumps(assets), "")
        raise AssertionError(f"unexpected gh call: {cmd}")


def test_asset_info_sees_draft_archive_release(tmp_path, monkeypatch):
    # Regression: ci-archive is a draft, so releases/tags/{tag} 404s and
    # asset_info reported every archived input as missing — CI re-downloaded
    # every pin from upstream on every run, and broke the moment the Termux
    # pool retired one (glib 2.90.1, 2026-11-26).
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    key = "upstream/sha256/aaaa"
    gh = DraftGh("ci-archive", {gh_assets.asset_name_for(key): b"pinned bytes"})
    info = gh_assets.asset_info(key, runner=gh)
    assert info == {"size": 12, "sha256": hashlib.sha256(b"pinned bytes").hexdigest()}
    # Identical bytes already archived: put is an idempotent no-op.
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    gh_assets.put(key, str(source), immutable=True, runner=gh)
    assert gh.uploads == []


def test_asset_listing_is_cached_per_runner(tmp_path, monkeypatch):
    # Regression (desktop run #8, 2026-11-26): every asset_info/put/download
    # re-listed the release's assets — several API calls per pinned input,
    # hundreds per run — until the installation rate limit (HTTP 403) failed
    # the archive step. One listing per (runner, tag) must serve the run.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = RecordingGh()
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    key = "upstream/sha256/aaaa"
    gh_assets.put(key, str(source), immutable=True, runner=gh, sleep=lambda _: None)
    assert gh_assets.asset_info(key, runner=gh, sleep=lambda _: None)["size"] == 12
    assert gh_assets.asset_info(key, runner=gh)["size"] == 12
    asset_listings = [c for c in gh.calls if c[1:2] == ["api"] and "/releases/tags/" in c[2]]
    assert len(asset_listings) == 1
    # The release-id lookup runs once per (runner, tag) too, but the
    # first put pays for it twice over: the ensure probe reads the list
    # four times while waiting out the draft-indexing lag (the release
    # does not exist yet), then the id lookup reads it once and caches
    # it. The later asset_info calls add no further lookups.
    release_lookups = [c for c in gh.calls if c[1:2] == ["api"] and "/releases?" in c[2]]
    assert len(release_lookups) == 5


def test_ensure_release_checks_existence_once_per_runner(tmp_path, monkeypatch):
    # Regression (face96b7 push runs, 2026-11-26): put() called
    # ensure_release per object, and each call ran a releases-list lookup
    # — one API call per pinned input on top of the listing — until the
    # installation rate limit (HTTP 403) failed the archive step. The
    # existence check must run once per (runner, tag) per process. The
    # first check waits out the draft-indexing lag (5/10/20s) before
    # concluding the release is missing and creating it.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = RecordingGh()
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    delays = []
    gh_assets.put("upstream/sha256/aaaa", str(source), immutable=True, runner=gh, sleep=delays.append)
    gh_assets.put("upstream/sha256/bbbb", str(source), immutable=True, runner=gh, sleep=delays.append)
    views = [c for c in gh.calls if c[1:3] == ["release", "view"]]
    creates = [c for c in gh.calls if c[1:3] == ["release", "create"]]
    assert views == []
    assert len(creates) == 1
    assert delays == [5.0, 10.0, 20.0]


class RateLimitedCreateGh:
    """Fake `gh` whose release creation dies on the installation API rate
    limit (HTTP 403), then succeeds — the rc.5 stable-release failure.
    No release exists yet, so the list-based existence probe reads
    empty until the create lands."""

    def __init__(self, failures=2):
        self.failures = failures
        self.creates = 0
        self.lists = 0

    def __call__(self, args, capture_output=True, text=True):
        assert args[0] == "gh"
        cmd = args[1:]
        if cmd[:1] == ["api"]:
            endpoint = cmd[1]
            if "/releases?" in endpoint:
                self.lists += 1
                return subprocess.CompletedProcess(args, 0, json.dumps([]), "")
            if "rate_limit" in endpoint:
                return subprocess.CompletedProcess(
                    args, 1, "", "HTTP 403: API rate limit exceeded for installation")
        if cmd[:2] == ["release", "create"]:
            self.creates += 1
            if self.creates <= self.failures:
                return subprocess.CompletedProcess(
                    args, 1, "", "HTTP 403: API rate limit exceeded for installation")
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(f"unexpected gh call: {cmd}")


def test_ensure_release_retries_create_on_rate_limit():
    # Regression (stable release rc.5-v0.23.6, run 46152351081, 2026-11-28):
    # three pre-build lanes died creating ci-archive with HTTP 403 (API
    # rate limit exceeded) — the create had no retry while put()'s upload
    # did. A rate-limit failure creating the release must wait and retry
    # with the same growing backoff instead of failing fast. The
    # existence probe first waits out the draft-indexing lag (5/10/20s)
    # before concluding the release is missing.
    gh = RateLimitedCreateGh(failures=2)
    delays = []
    assert gh_assets.ensure_release("ci-archive", runner=gh, sleep=delays.append) == "ci-archive"
    assert gh.lists == 4
    assert gh.creates == 3
    assert len(delays) == 5
    assert delays[:3] == [5.0, 10.0, 20.0]
    assert 30.0 <= delays[3] <= 60.0
    assert 90.0 <= delays[4] <= 120.0


class FlakyGh:
    """Fake `gh` whose first asset download fails transiently (a concurrent
    run's upload replaced the asset between listing and download)."""

    def __init__(self, data):
        self.data = data
        self.downloads = 0

    def __call__(self, args, capture_output=True, text=True):
        assert args[0] == "gh"
        cmd = args[1:]
        if cmd[:1] == ["api"]:
            endpoint = cmd[1]
            if "/releases/assets/" in endpoint:
                self.downloads += 1
                if self.downloads == 1:
                    return subprocess.CompletedProcess(args, 1, b"", b"HTTP 404: Not Found")
                return subprocess.CompletedProcess(args, 0, self.data, b"")
            assets = [{"id": 424242, "name": "upstream__sha256__aaaa", "size": len(self.data),
                       "digest": "sha256:" + hashlib.sha256(self.data).hexdigest()}]
            return subprocess.CompletedProcess(args, 0, json.dumps(assets), "")
        raise AssertionError(f"unexpected gh call: {cmd}")


def test_download_retries_once_on_transient_failure(tmp_path, monkeypatch):
    # Regression (archive-inputs run #10, 2026-11-26): three runs staging
    # into the same ci-archive release raced — one run's upload replaced
    # an asset another run was downloading (HTTP 404 on the old asset
    # id). One retry re-lists and re-downloads by id.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = FlakyGh(b"pinned bytes")
    target = tmp_path / "out"
    gh_assets.download("upstream/sha256/aaaa", target, expected_size=12,
                       expected_sha256=hashlib.sha256(b"pinned bytes").hexdigest(),
                       runner=gh)
    assert target.read_bytes() == b"pinned bytes"
    assert gh.downloads == 2


class FlakyUploadGh(RecordingGh):
    """RecordingGh whose first upload dies the way a lost --clobber race
    does: HTTP 404 on the asset id another run just replaced."""

    def __init__(self):
        super().__init__()
        self.uploads = 0

    def __call__(self, args, capture_output=True, text=True):
        if args[1:3] == ["api", "--method"] and args[3] == "POST":
            self.uploads += 1
            if self.uploads == 1:
                return subprocess.CompletedProcess(
                    args, 1, "", "HTTP 404: Not Found")
        return super().__call__(args, capture_output=capture_output, text=text)


def test_put_retries_once_on_transient_upload_failure(tmp_path, monkeypatch):
    # Regression (stable release v0.23.6 run 45834643789, 2026-11-26): five
    # jobs staged pinned inputs into the same ci-archive release at once;
    # one job's --clobber upload replaced an asset another job was still
    # uploading, and the loser died with HTTP 404 on the old asset id. The
    # by-id upload retries a transient 404 with a short backoff instead of
    # the one immediate retry; keys are content-addressed, so the retried
    # upload lands identical bytes.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = FlakyUploadGh()
    # The retry under test is the upload retry: the archive release
    # already exists in that scenario, so pre-create it — otherwise the
    # ensure probe waits out the draft-indexing lag before the first
    # create and its sleeps pollute the delay assertion below.
    gh.releases["ci-archive"] = {}
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    key = "upstream/sha256/aaaa"
    delays = []
    gh_assets.put(key, str(source), immutable=True, runner=gh, sleep=delays.append)
    assert gh.uploads == 2
    assert gh.releases["ci-archive"] == {gh_assets.asset_name_for(key): b"pinned bytes"}
    assert len(delays) == 1
    assert 2.0 <= delays[0] <= 4.0


class RacingUploadGh(RecordingGh):
    """RecordingGh whose first upload loses the race to a concurrent job:
    the rival's upload of the same asset lands first and ours dies with
    HTTP 422 "ReleaseAsset.name already exists". ``rival_bytes`` is what
    the rival landed — identical bytes for content-addressed keys."""

    def __init__(self, rival_bytes):
        super().__init__()
        self.rival_bytes = rival_bytes
        self.uploads = 0

    def __call__(self, args, capture_output=True, text=True):
        if args[1:3] == ["api", "--method"] and args[3] == "POST":
            self.uploads += 1
            if self.uploads == 1:
                url = args[4]
                asset = parse_qs(urlsplit(url).query)["name"][0]
                tag = self._tag_for(int(urlsplit(url).path.split("/releases/")[1].split("/")[0]))
                self.releases.setdefault(tag, {})[asset] = self.rival_bytes
                return subprocess.CompletedProcess(
                    args, 1, "", "HTTP 422: ReleaseAsset.name already exists")
        return super().__call__(args, capture_output=capture_output, text=text)


def test_put_treats_existing_same_digest_asset_as_success(tmp_path, monkeypatch):
    # Regression (stable release run, 2026-11-27): many jobs upload the
    # same content-addressed asset into the ci-archive draft at once; the
    # loser's upload dies with HTTP 422 "already exists" even though the
    # winner landed identical bytes. A fresh listing showing the asset
    # with a matching digest is success — no retry needed.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = RacingUploadGh(b"pinned bytes")
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    key = "upstream/sha256/aaaa"
    gh_assets.put(key, str(source), immutable=True, runner=gh, sleep=lambda _: None)
    assert gh.uploads == 1
    assert gh.releases["ci-archive"] == {gh_assets.asset_name_for(key): b"pinned bytes"}


def test_put_retries_when_existing_asset_digest_differs(tmp_path, monkeypatch):
    # Same race, but the asset that landed first is NOT our bytes: the
    # fresh-listing check must not claim success — the stale asset is
    # deleted by id and the upload retried, so our bytes land.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = RacingUploadGh(b"rival bytes!")
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    key = "upstream/sha256/aaaa"
    gh_assets.put(key, str(source), immutable=False, runner=gh, sleep=lambda _: None)
    assert gh.uploads == 2
    deletes = [c for c in gh.calls if c[1:3] == ["api", "--method"] and c[3] == "DELETE"]
    assert len(deletes) == 1
    assert gh.releases["ci-archive"] == {gh_assets.asset_name_for(key): b"pinned bytes"}


def test_put_refuses_to_replace_immutable_asset_after_422(tmp_path, monkeypatch):
    # The immutability guard holds on the race path too: a rival asset
    # with different bytes under an immutable key is refused, never
    # deleted-and-replaced.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = RacingUploadGh(b"rival bytes!")
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    key = "upstream/sha256/aaaa"
    with pytest.raises(gh_assets.ArchiveError, match="Refusing to replace immutable"):
        gh_assets.put(key, str(source), immutable=True, runner=gh, sleep=lambda _: None)
    assert gh.uploads == 1
    deletes = [c for c in gh.calls if c[1:3] == ["api", "--method"] and c[3] == "DELETE"]
    assert deletes == []
    assert gh.releases["ci-archive"] == {gh_assets.asset_name_for(key): b"rival bytes!"}


class RateLimitedUploadGh(RecordingGh):
    """RecordingGh whose first uploads die on the installation API rate
    limit (HTTP 403), then succeed — the rc.2 stable-release failure."""

    def __init__(self, failures=2):
        super().__init__()
        self.failures = failures
        self.uploads = 0

    def __call__(self, args, capture_output=True, text=True):
        if args[1:3] == ["api", "--method"] and args[3] == "POST":
            self.uploads += 1
            if self.uploads <= self.failures:
                return subprocess.CompletedProcess(
                    args, 1, "", "HTTP 403: API rate limit exceeded for installation")
        return super().__call__(args, capture_output=capture_output, text=text)


def test_put_retries_rate_limit_with_growing_backoff(tmp_path, monkeypatch):
    # Regression (stable release rc.2-v0.23.6, run 46017070348, 2026-11-27):
    # many jobs staging pinned inputs into ci-archive at once exhausted
    # the installation API quota, and every upload died with HTTP 403 —
    # the old code treated it like a lost --clobber race (one fresh-listing
    # check, one retry) and failed. A rate-limit failure must wait and
    # retry with growing backoff instead of failing fast.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = RateLimitedUploadGh(failures=2)
    # The retry under test is the upload retry: the archive release
    # already exists in that scenario, so pre-create it — otherwise the
    # ensure probe waits out the draft-indexing lag before the first
    # create and its sleeps pollute the delay assertion below.
    gh.releases["ci-archive"] = {}
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    key = "upstream/sha256/aaaa"
    delays = []
    gh_assets.put(key, str(source), immutable=True, runner=gh, sleep=delays.append)
    assert gh.uploads == 3
    assert gh.releases["ci-archive"] == {gh_assets.asset_name_for(key): b"pinned bytes"}
    assert len(delays) == 2
    assert delays[0] < delays[1]
    assert 30.0 <= delays[0] <= 60.0
    assert 90.0 <= delays[1] <= 120.0


class Always422UploadGh(RecordingGh):
    """RecordingGh whose uploads always die with HTTP 422 — a rival's
    upload landed first every time, but the asset never shows up in the
    listing (the release index has not caught up)."""

    def __init__(self):
        super().__init__()
        self.uploads = 0

    def __call__(self, args, capture_output=True, text=True):
        if args[1:3] == ["api", "--method"] and args[3] == "POST":
            self.uploads += 1
            return subprocess.CompletedProcess(
                args, 1, "", "HTTP 422: ReleaseAsset.name already exists")
        return super().__call__(args, capture_output=capture_output, text=text)


def test_put_retries_persistent_upload_conflict_with_short_backoff(tmp_path, monkeypatch):
    # A 422 "already exists" whose asset never appears in the listing is
    # an indexing lag, not a rate limit: it is retried with the SHORT
    # backoff (2/5/10s), not the rate-limit clock — and still raises after
    # the attempts run out, without sleeping through a quota reset for an
    # error waiting cannot fix.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = Always422UploadGh()
    # The retry under test is the upload retry: the archive release
    # already exists in that scenario, so pre-create it — otherwise the
    # ensure probe waits out the draft-indexing lag before the first
    # create and its sleeps pollute the delay assertion below.
    gh.releases["ci-archive"] = {}
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    key = "upstream/sha256/aaaa"
    delays = []
    with pytest.raises(gh_assets.ArchiveError):
        gh_assets.put(key, str(source), immutable=True, runner=gh, sleep=delays.append)
    assert gh.uploads == 4
    assert len(delays) == 3
    assert 2.0 <= delays[0] <= 4.0
    assert 5.0 <= delays[1] <= 7.0
    assert 10.0 <= delays[2] <= 12.0


class RateLimitedDownloadGh:
    """Fake `gh` whose first downloads die on the installation API rate
    limit (HTTP 403), then succeed — the rc.3 stable-release failure."""

    def __init__(self, data, failures=3):
        self.data = data
        self.failures = failures
        self.downloads = 0

    def __call__(self, args, capture_output=True, text=True):
        assert args[0] == "gh"
        cmd = args[1:]
        if cmd[:1] == ["api"]:
            endpoint = cmd[1]
            if "rate_limit" in endpoint:
                return subprocess.CompletedProcess(
                    args, 1, "", "HTTP 403: API rate limit exceeded for installation")
            if "/releases/assets/" in endpoint:
                self.downloads += 1
                if self.downloads <= self.failures:
                    return subprocess.CompletedProcess(
                        args, 1, b"", b"HTTP 403: API rate limit exceeded for installation")
                return subprocess.CompletedProcess(args, 0, self.data, b"")
            assets = [{"id": 424242, "name": "upstream__sha256__aaaa", "size": len(self.data),
                       "digest": "sha256:" + hashlib.sha256(self.data).hexdigest()}]
            return subprocess.CompletedProcess(args, 0, json.dumps(assets), "")
        raise AssertionError(f"unexpected gh call: {cmd}")


def test_download_retries_rate_limit_with_growing_backoff(tmp_path, monkeypatch):
    # Regression (stable release rc.3-v0.23.6, run 46024985528, 2026-11-27):
    # many jobs staging pinned inputs into ci-archive at once exhausted
    # the installation API quota, and downloads died with HTTP 403 (the
    # termux-checks lane) or 'no assets match the file pattern' while a
    # rival --clobber upload was still landing (darwin-arm64, termux) —
    # the old code retried once, immediately, and failed. A transient
    # download failure must wait and retry with the same growing backoff
    # put() uses, keeping the one immediate retry for the fast race.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = RateLimitedDownloadGh(b"pinned bytes", failures=3)
    target = tmp_path / "out"
    delays = []
    gh_assets.download("upstream/sha256/aaaa", target, expected_size=12,
                       expected_sha256=hashlib.sha256(b"pinned bytes").hexdigest(),
                       runner=gh, sleep=delays.append)
    assert target.read_bytes() == b"pinned bytes"
    assert gh.downloads == 4
    assert len(delays) == 2
    assert delays[0] < delays[1]
    assert 30.0 <= delays[0] <= 60.0
    assert 90.0 <= delays[1] <= 120.0


class NotFoundDownloadGh:
    """Fake `gh` whose first downloads die with 'release not found', then
    succeed — the release is created by a racing lane a moment later."""

    def __init__(self, data, failures=2):
        self.data = data
        self.failures = failures
        self.downloads = 0

    def __call__(self, args, capture_output=True, text=True):
        assert args[0] == "gh"
        cmd = args[1:]
        if cmd[:1] == ["api"]:
            endpoint = cmd[1]
            if "/releases/assets/" in endpoint:
                self.downloads += 1
                if self.downloads <= self.failures:
                    return subprocess.CompletedProcess(args, 1, b"", b"release not found")
                return subprocess.CompletedProcess(args, 0, self.data, b"")
            assets = [{"id": 424242, "name": "upstream__sha256__aaaa", "size": len(self.data),
                       "digest": "sha256:" + hashlib.sha256(self.data).hexdigest()}]
            return subprocess.CompletedProcess(args, 0, json.dumps(assets), "")
        raise AssertionError(f"unexpected gh call: {cmd}")


def test_download_retries_when_release_not_found(tmp_path, monkeypatch):
    # Regression (stable release rc.5-v0.23.6, run 46152351081, 2026-11-28):
    # the win32-x64 pre-build lane died downloading from ci-archive with
    # "release not found" — the create in another lane had failed first
    # (HTTP 403), so the release did not exist yet. A download that cannot
    # find the release yet must wait and retry like any transient failure,
    # not fail after the one immediate retry.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = NotFoundDownloadGh(b"pinned bytes", failures=2)
    target = tmp_path / "out"
    delays = []
    gh_assets.download("upstream/sha256/aaaa", target, expected_size=12,
                       expected_sha256=hashlib.sha256(b"pinned bytes").hexdigest(),
                       runner=gh, sleep=delays.append)
    assert target.read_bytes() == b"pinned bytes"
    assert gh.downloads == 3
    assert len(delays) == 1
    assert 30.0 <= delays[0] <= 60.0


class Always401DownloadGh:
    """Fake `gh` whose downloads always die with HTTP 401 — a permanent
    failure (bad credentials), not a rate limit or a race."""

    def __init__(self):
        self.downloads = 0
        # Listed so the download is attempted (the by-id download needs
        # a row to read); the GET always 401s, so the bytes never land.
        self.data = b"pinned bytes"

    def __call__(self, args, capture_output=True, text=True):
        assert args[0] == "gh"
        cmd = args[1:]
        if cmd[:1] == ["api"]:
            endpoint = cmd[1]
            if "/releases/assets/" in endpoint:
                self.downloads += 1
                return subprocess.CompletedProcess(args, 1, b"", b"HTTP 401: Bad credentials")
            assets = [{"id": 424242, "name": "upstream__sha256__aaaa", "size": len(self.data),
                       "digest": "sha256:" + hashlib.sha256(self.data).hexdigest()}]
            return subprocess.CompletedProcess(args, 0, json.dumps(assets), "")
        raise AssertionError(f"unexpected gh call: {cmd}")


def test_download_does_not_backoff_on_non_transient_error(tmp_path, monkeypatch):
    # A permanent download failure must fail fast: the one immediate retry
    # from the old behaviour, then raise — no sleeping through the backoff
    # for an error that waiting cannot fix.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = Always401DownloadGh()
    target = tmp_path / "out"
    delays = []
    with pytest.raises(gh_assets.ArchiveError):
        gh_assets.download("upstream/sha256/aaaa", target, expected_size=12,
                           expected_sha256=hashlib.sha256(b"pinned bytes").hexdigest(),
                           runner=gh, sleep=delays.append)
    assert gh.downloads == 2
    assert delays == []


class ResetAwareRateLimitedUploadGh(RecordingGh):
    """RecordingGh whose uploads die on the installation API rate limit,
    while `gh api rate_limit` reports the core reset epoch — the rc.7
    stable-release failure."""

    def __init__(self, failures=2, reset_in_seconds=120.0):
        super().__init__()
        self.failures = failures
        self.reset_in_seconds = reset_in_seconds
        self.uploads = 0
        self.rate_limit_calls = 0

    def __call__(self, args, capture_output=True, text=True):
        import time

        if args[1:3] == ["api", "--method"] and args[3] == "POST":
            self.uploads += 1
            if self.uploads <= self.failures:
                return subprocess.CompletedProcess(
                    args, 1, "", "HTTP 403: API rate limit exceeded for installation")
        if args[1:2] == ["api"] and "rate_limit" in args[2]:
            self.rate_limit_calls += 1
            if self.rate_limit_calls == 1:
                reset = int(time.time()) + int(self.reset_in_seconds)
            else:
                reset = int(time.time()) - 10
            return subprocess.CompletedProcess(args, 0, str(reset), "")
        return super().__call__(args, capture_output=capture_output, text=text)


def test_put_waits_until_rate_limit_reset_then_succeeds(tmp_path, monkeypatch):
    # Regression (stable release rc.7-v0.23.6, run 46449070764, 2026-11-30):
    # four pre-build lanes died uploading to ci-archive with HTTP 403 (API
    # rate limit exceeded, request 15:21:10 UTC) even though put() already
    # retried with 30/90/240s backoff — the quota only resets at the top of
    # the hour, ~39 minutes later, so the fixed backoff was exhausted long
    # before the reset. A rate-limit retry must read the reset epoch
    # (`gh api rate_limit`, which does not consume quota) and wait until
    # the reset instead of sleeping through a fixed backoff.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = ResetAwareRateLimitedUploadGh(failures=2, reset_in_seconds=120.0)
    # The retry under test is the upload retry: the archive release
    # already exists in that scenario, so pre-create it — otherwise the
    # ensure probe waits out the draft-indexing lag before the first
    # create and its sleeps pollute the delay assertion below.
    gh.releases["ci-archive"] = {}
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    key = "upstream/sha256/aaaa"
    delays = []
    gh_assets.put(key, str(source), immutable=True, runner=gh, sleep=delays.append)
    assert gh.uploads == 3
    assert gh.releases["ci-archive"] == {gh_assets.asset_name_for(key): b"pinned bytes"}
    assert gh.rate_limit_calls == 2
    assert len(delays) == 2
    assert 120.0 <= delays[0] <= 140.0  # until reset (+10s buffer), not 30s backoff
    assert 90.0 <= delays[1] <= 120.0  # reset already past: growing backoff


class UnavailableRateLimitGh(RecordingGh):
    """RecordingGh whose uploads die on the installation rate limit while
    `gh api rate_limit` itself fails — the reset probe must never break
    the retry."""

    def __init__(self, failures=2):
        super().__init__()
        self.failures = failures
        self.uploads = 0

    def __call__(self, args, capture_output=True, text=True):
        if args[1:3] == ["api", "--method"] and args[3] == "POST":
            self.uploads += 1
            if self.uploads <= self.failures:
                return subprocess.CompletedProcess(
                    args, 1, "", "HTTP 403: API rate limit exceeded for installation")
        if args[1:2] == ["api"] and "rate_limit" in args[2]:
            return subprocess.CompletedProcess(
                args, 1, "", "HTTP 403: API rate limit exceeded for installation")
        return super().__call__(args, capture_output=capture_output, text=text)


def test_put_falls_back_to_backoff_when_rate_limit_endpoint_fails(tmp_path, monkeypatch):
    # The reset probe must never break the retry: when `gh api rate_limit`
    # itself fails (it is exempt from the quota, but the CLI can still
    # fail), the upload retry falls back to the growing backoff.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = UnavailableRateLimitGh(failures=2)
    # The retry under test is the upload retry: the archive release
    # already exists in that scenario, so pre-create it — otherwise the
    # ensure probe waits out the draft-indexing lag before the first
    # create and its sleeps pollute the delay assertion below.
    gh.releases["ci-archive"] = {}
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    key = "upstream/sha256/aaaa"
    delays = []
    gh_assets.put(key, str(source), immutable=True, runner=gh, sleep=delays.append)
    assert gh.uploads == 3
    assert gh.releases["ci-archive"] == {gh_assets.asset_name_for(key): b"pinned bytes"}
    assert len(delays) == 2
    assert 30.0 <= delays[0] <= 60.0
    assert 90.0 <= delays[1] <= 120.0


class RateLimitedListGh:
    """Fake `gh` whose releases list dies on the installation rate limit,
    then reports the release exists — the rc.7 termux-checks failure."""

    def __init__(self, failures=2):
        self.failures = failures
        self.lists = 0
        self.creates = 0

    def __call__(self, args, capture_output=True, text=True):
        assert args[0] == "gh"
        cmd = args[1:]
        if cmd[:1] == ["api"]:
            endpoint = cmd[1]
            if "/releases?" in endpoint:
                self.lists += 1
                if self.lists <= self.failures:
                    return subprocess.CompletedProcess(
                        args, 1, "", "HTTP 403: API rate limit exceeded for installation")
                rows = [{"id": 458580629, "tag_name": "ci-archive", "draft": True}]
                return subprocess.CompletedProcess(args, 0, json.dumps(rows), "")
            if "rate_limit" in endpoint:
                return subprocess.CompletedProcess(
                    args, 1, "", "HTTP 403: API rate limit exceeded for installation")
        if cmd[:2] == ["release", "create"]:
            self.creates += 1
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(f"unexpected gh call: {cmd}")


def test_ensure_release_retries_list_on_rate_limit_without_creating():
    # Regression (stable release rc.7-v0.23.6, run 46449070764, 2026-11-30):
    # termux-checks "Verify bionic runtime tools" failed in `gh release
    # create ci-archive` with HTTP 403 — the lookup had failed on the rate
    # limit, the code read that as "release does not exist" and tried to
    # create it, which hit the same limit. A 403 on the lookup must wait
    # and re-check existence; only a list that stays empty may create.
    gh = RateLimitedListGh(failures=2)
    delays = []
    assert gh_assets.ensure_release("ci-archive", runner=gh, sleep=delays.append) == "ci-archive"
    assert gh.lists == 3
    assert gh.creates == 0
    assert len(delays) == 2
    assert 30.0 <= delays[0] <= 60.0
    assert 90.0 <= delays[1] <= 120.0


class FailingListGh:
    """Fake `gh` whose releases list always fails with an auth error."""

    def __init__(self):
        self.lists = 0
        self.creates = 0

    def __call__(self, args, capture_output=True, text=True):
        assert args[0] == "gh"
        cmd = args[1:]
        if cmd[:1] == ["api"] and "/releases?" in cmd[1]:
            self.lists += 1
            return subprocess.CompletedProcess(args, 1, "", "HTTP 401: Bad credentials")
        if cmd[:2] == ["release", "create"]:
            self.creates += 1
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(f"unexpected gh call: {cmd}")


def test_ensure_release_raises_without_creating_on_list_auth_failure():
    # A lookup failure that is neither a rate limit nor a not-found must
    # fail fast: creating a release on an auth failure (or any other
    # unexpected lookup error) only adds a second failing call.
    gh = FailingListGh()
    with pytest.raises(gh_assets.ArchiveError):
        gh_assets.ensure_release("ci-archive", runner=gh, sleep=lambda _: None)
    assert gh.lists == 1
    assert gh.creates == 0


class RateLimitedListingGh:
    """Fake `gh` whose by-tag asset listing dies on the installation rate
    limit, then succeeds — the listing is the first API call put() makes,
    so a 403 there used to raise before any upload retry could run."""

    def __init__(self, data, failures=2):
        self.data = data
        self.failures = failures
        self.listings = 0

    def __call__(self, args, capture_output=True, text=True):
        assert args[0] == "gh"
        cmd = args[1:]
        if cmd[:1] == ["api"]:
            if "rate_limit" in cmd[1]:
                return subprocess.CompletedProcess(
                    args, 1, "", "HTTP 403: API rate limit exceeded for installation")
            self.listings += 1
            if self.listings <= self.failures:
                return subprocess.CompletedProcess(
                    args, 1, "", "HTTP 403: API rate limit exceeded for installation")
            assets = [{"id": 424242, "name": "upstream__sha256__aaaa", "size": len(self.data),
                       "digest": "sha256:" + hashlib.sha256(self.data).hexdigest()}]
            return subprocess.CompletedProcess(args, 0, json.dumps(assets), "")
        raise AssertionError(f"unexpected gh call: {cmd}")


def test_asset_listing_retries_on_rate_limit(tmp_path, monkeypatch):
    # Regression (stable release rc.7-v0.23.6, run 46449070764): the 403
    # could strike the asset listing itself, and _list_assets raised
    # ArchiveError immediately — no retry, no backoff. A rate-limited
    # listing must wait and retry like the upload and the create.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = RateLimitedListingGh(b"pinned bytes", failures=2)
    delays = []
    info = gh_assets.asset_info("upstream/sha256/aaaa", runner=gh, sleep=delays.append)
    assert info == {"size": 12, "sha256": hashlib.sha256(b"pinned bytes").hexdigest()}
    assert gh.listings == 3
    assert len(delays) == 2
    assert 30.0 <= delays[0] <= 60.0
    assert 90.0 <= delays[1] <= 120.0

# ---------------------------------------------------------------------------
# rc.12 pre-build race: upload by release id, no --clobber, short retry
# ---------------------------------------------------------------------------


class ByIdGh:
    """Fake `gh` modelling the real CLI against a DRAFT archive release.

    The by-tag endpoint 404s (a draft has no tag ref — proven live against
    draft 458580629), the release list carries the draft with its numeric
    id, assets upload by id through uploads.github.com, and `release
    upload` fails with "release not found": the CLI resolves the release
    by tag, which is the rc.11 darwin-arm64 failure.
    """

    def __init__(self, tag="ci-archive", release_id=458580629, assets=None,
                 post_failures=(), delete_failures=(), list_delay=0):
        self.tag = tag
        self.release_id = release_id
        # asset name -> [id, bytes]
        self.assets = {name: [aid, data] for name, (aid, data) in dict(assets or {}).items()}
        self.post_failures = list(post_failures)
        self.delete_failures = list(delete_failures)
        # The releases list is eventually indexed: the first `list_delay`
        # list reads return no rows, then the draft appears — the rc.12
        # win32-x64 failure, where the archive draft was created one
        # second before the first list read.
        self.list_delay = list_delay
        self.list_calls = 0
        self.uploads = 0
        self.upload_calls = []
        self.calls = []
        self.deletes = []
        self._next_asset_id = 900000

    def _asset_rows(self):
        return [{"id": aid, "name": name, "size": len(data),
                 "digest": "sha256:" + hashlib.sha256(data).hexdigest()}
                for name, (aid, data) in self.assets.items()]

    def _release_rows(self):
        return [{"id": self.release_id, "tag_name": self.tag, "draft": True}]

    def __call__(self, args, capture_output=True, text=True):
        assert args[0] == "gh"
        self.calls.append(list(args))
        cmd = args[1:]
        if cmd[:2] == ["release", "view"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        if cmd[:2] == ["release", "create"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        if cmd[:2] == ["release", "upload"]:
            return subprocess.CompletedProcess(args, 1, "", "release not found")
        if cmd[:1] == ["api"]:
            if cmd[1:3] == ["--method", "POST"]:
                return self._upload(args)
            if cmd[1:3] == ["--method", "DELETE"]:
                return self._delete(args)
            endpoint = cmd[1]
            if "/releases/tags/" in endpoint:
                return subprocess.CompletedProcess(args, 1, "", "HTTP 404: Not Found")
            if f"/releases/{self.release_id}/assets" in endpoint:
                return subprocess.CompletedProcess(args, 0, json.dumps(self._asset_rows()), "")
            if endpoint.rstrip("/").endswith("/releases") or "/releases?" in endpoint:
                self.list_calls += 1
                if self.list_calls <= self.list_delay:
                    return subprocess.CompletedProcess(args, 0, json.dumps([]), "")
                return subprocess.CompletedProcess(args, 0, json.dumps(self._release_rows()), "")
            if "rate_limit" in endpoint:
                return subprocess.CompletedProcess(args, 1, "", "HTTP 403: API rate limit exceeded")
        raise AssertionError(f"unexpected gh call: {cmd}")

    def _upload(self, args):
        from urllib.parse import parse_qs, urlsplit

        cmd = args[1:]
        self.uploads += 1
        self.upload_calls.append(list(args))
        if self.post_failures:
            rc, err = self.post_failures.pop(0)
            return subprocess.CompletedProcess(args, rc, "", err)
        url = cmd[3]
        name = parse_qs(urlsplit(url).query)["name"][0]
        source = Path(cmd[cmd.index("--input") + 1])
        if name in self.assets:
            return subprocess.CompletedProcess(
                args, 1, "", "HTTP 422: ReleaseAsset.name already exists")
        self._next_asset_id += 1
        self.assets[name] = [self._next_asset_id, source.read_bytes()]
        return subprocess.CompletedProcess(
            args, 0, json.dumps({"id": self._next_asset_id, "name": name}), "")

    def _delete(self, args):
        cmd = args[1:]
        asset_id = int(cmd[3].rsplit("/", 1)[-1])
        self.deletes.append(asset_id)
        if self.delete_failures:
            rc, err = self.delete_failures.pop(0)
            if rc == 1 and "404" in err:
                # A 404 means the asset is already gone — a rival deleted
                # it first — so the name is free for the re-upload.
                for name, (aid, _data) in list(self.assets.items()):
                    if aid == asset_id:
                        del self.assets[name]
            return subprocess.CompletedProcess(args, rc, "", err)
        for name, (aid, _data) in list(self.assets.items()):
            if aid == asset_id:
                del self.assets[name]
                return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 1, "", "HTTP 404: Not Found")


def test_put_uploads_by_release_id_never_by_tag(tmp_path, monkeypatch):
    # Regression (stable release rc.11-v0.23.6, run 47096746988): four
    # pre-build lanes staged into the ci-archive draft with `gh release
    # upload ci-archive --clobber`; darwin-arm64 died with "release not
    # found" while draft 458580629 existed — the CLI resolves the release
    # by tag, and the by-tag endpoint 404s on drafts. Uploads must resolve
    # the draft by release id and POST to uploads.github.com, never through
    # `gh release upload` and never with --clobber.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = ByIdGh()
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    key = "upstream/sha256/aaaa"
    gh_assets.put(key, str(source), immutable=True, runner=gh)
    assert gh.uploads == 1
    (call,) = gh.upload_calls
    assert call[1:3] == ["api", "--method"]
    assert call[3] == "POST"
    assert call[4].startswith(
        "https://uploads.github.com/repos/{owner}/{repo}/releases/458580629/assets?name=")
    assert call[4].endswith("?name=" + gh_assets.asset_name_for(key))
    assert gh.assets[gh_assets.asset_name_for(key)][1] == b"pinned bytes"
    assert not [c for c in gh.calls if c[1:3] == ["release", "upload"]]


def test_put_retries_release_id_lookup_while_draft_indexes(tmp_path, monkeypatch):
    # Regression (stable release rc.12-v0.23.6, run 47161995973): win32-x64
    # staged one second after the archive draft was created and died on
    # "archive release not found" — the releases list had not indexed the
    # draft yet. A list read that finds nothing must wait and retry
    # (same shape as the pre-dispatch draft check) instead of raising.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "archive-rc.12-v0.23.6")
    gh = ByIdGh(tag="archive-rc.12-v0.23.6", release_id=468157711, list_delay=2)
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    key = "upstream/sha256/aaaa"
    delays = []
    gh_assets.put(key, str(source), immutable=True, runner=gh, sleep=delays.append)
    assert gh.uploads == 1
    assert gh.assets[gh_assets.asset_name_for(key)][1] == b"pinned bytes"
    assert delays == [5.0]


def test_put_still_raises_when_archive_release_never_lists(tmp_path, monkeypatch):
    # The retry is bounded: a draft that never appears in the releases
    # list still raises "archive release not found" after the last try,
    # instead of waiting forever or uploading against a guessed id. The
    # wait now runs in two stages — the ensure probe waits out the
    # indexing lag before creating (5/10/20s), then the release-id
    # lookup waits the same window again (5/10/20s) before giving up —
    # so a list that never catches up still fails loudly, after one
    # create attempt and no upload.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "archive-rc.12-v0.23.6")
    gh = ByIdGh(tag="archive-rc.12-v0.23.6", release_id=468157711, list_delay=99)
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    delays = []
    with pytest.raises(gh_assets.ArchiveError, match="archive release not found"):
        gh_assets.put("upstream/sha256/aaaa", str(source), immutable=True,
                      runner=gh, sleep=delays.append)
    assert gh.uploads == 0
    assert delays == [5.0, 10.0, 20.0, 5.0, 10.0, 20.0]
    assert len([c for c in gh.calls if c[1:3] == ["release", "create"]]) == 1


def test_put_retries_transient_upload_404_with_short_backoff(tmp_path, monkeypatch):
    # Regression (stable release rc.11-v0.23.6, run 47096746988): win32-x64
    # died with HTTP 404 uploading one asset to the draft, and the one
    # immediate retry died the same way — the release index is eventually
    # consistent. A transient 404 on the by-id upload must wait a short
    # backoff and retry instead of failing the lane.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = ByIdGh(post_failures=[(1, "HTTP 404: Not Found")])
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    key = "upstream/sha256/aaaa"
    delays = []
    gh_assets.put(key, str(source), immutable=True, runner=gh, sleep=delays.append)
    assert gh.uploads == 2
    assert gh.assets[gh_assets.asset_name_for(key)][1] == b"pinned bytes"
    assert len(delays) == 1
    assert 2.0 <= delays[0] <= 4.0


def test_put_replaces_stale_asset_by_id_after_422(tmp_path, monkeypatch):
    # Regression (stable release rc.11-v0.23.6, run 47096746988): termux
    # died with HTTP 404 deleting asset 826932810 — the --clobber
    # delete-then-upload of four parallel lanes raced, and the loser
    # deleted an asset id a rival had already replaced. A 422 "already
    # exists" must resolve the stale asset by id, delete it by id (a 404
    # there means a rival already deleted it), then upload the new bytes.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    asset = gh_assets.asset_name_for("upstream/sha256/aaaa")
    gh = ByIdGh(assets={asset: (826932810, b"stale bytes......")},
                delete_failures=[(1, "HTTP 404: Not Found")])
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    key = "upstream/sha256/aaaa"
    delays = []
    gh_assets.put(key, str(source), immutable=False, runner=gh, sleep=delays.append)
    assert gh.deletes == [826932810]
    assert gh.uploads == 2
    assert gh.assets[asset][1] == b"pinned bytes"
    assert delays == []


class PagedListGh:
    """Fake `gh` whose releases list carries the draft only on page 2."""

    def __init__(self, tag="ci-archive", release_id=458580629):
        self.tag = tag
        self.release_id = release_id

    def __call__(self, args, capture_output=True, text=True):
        assert args[0] == "gh"
        cmd = args[1:]
        if cmd[:1] == ["api"]:
            endpoint = cmd[1]
            if "/releases/tags/" in endpoint:
                return subprocess.CompletedProcess(args, 1, "", "HTTP 404: Not Found")
            if "/releases?" in endpoint:
                page = 2 if "page=2" in endpoint else 1
                if page == 1:
                    rows = [{"id": 1000 + i, "tag_name": f"other-{i}", "draft": False}
                            for i in range(100)]
                else:
                    rows = [{"id": self.release_id, "tag_name": self.tag, "draft": True}]
                return subprocess.CompletedProcess(args, 0, json.dumps(rows), "")
            if f"/releases/{self.release_id}/assets" in endpoint:
                rows = [{"id": 7, "name": "upstream__sha256__aaaa", "size": 12,
                         "digest": "sha256:" + hashlib.sha256(b"pinned bytes").hexdigest()}]
                return subprocess.CompletedProcess(args, 0, json.dumps(rows), "")
        raise AssertionError(f"unexpected gh call: {cmd}")


def test_asset_listing_finds_draft_beyond_first_page(tmp_path, monkeypatch):
    # Regression: the by-tag fallback listed releases with per_page=100
    # and read only the first page — once the repo holds more than 100
    # releases, the draft falls off page 1 and every archived input looks
    # missing. The list must be paginated until the tag is found.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = PagedListGh()
    info = gh_assets.asset_info("upstream/sha256/aaaa", runner=gh)
    assert info == {"size": 12, "sha256": hashlib.sha256(b"pinned bytes").hexdigest()}


def test_put_splits_asset_at_github_size_limit_instead_of_refusing(tmp_path, monkeypatch):
    # Regression (stable release rc.13-v0.23.6, run 47231143019): the
    # win32-x64 Store MSIX died staging with `gh: Validation Failed
    # (HTTP 422)` — the file was over GitHub's 2 GiB per-asset cap,
    # which the upload endpoint validates up front from Content-Length
    # (proven live against the rc.13 draft: a 2 GiB + 1 byte probe 422s
    # in ~1s with `{"field": "size", "message": "size must be less than
    # 2147483648"}`, while the exact failing asset name uploads fine at
    # 26 bytes, and the win32-arm64 MSIX at 1,876,662,632 bytes landed in
    # the same archive). rc.4 hit it again at 2,853,902,286 bytes: the
    # transport now splits an over-limit object into .partNNN slices
    # under the cap instead of refusing it.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    monkeypatch.setattr(gh_assets, "file_sha256", lambda path: "0" * 64)
    gh = NoReadUploadGh()
    source = tmp_path / "input"
    source.write_bytes(b"")
    os.truncate(source, 2_147_483_648)
    assert source.stat().st_size == 2_147_483_648
    gh_assets.put("upstream/sha256/aaaa", str(source), immutable=True, runner=gh, sleep=lambda _: None)
    assert gh.uploads == 2  # two slices, each under the cap


class NoReadUploadGh(RecordingGh):
    """RecordingGh whose uploads succeed without reading the posted file
    — a just-below-limit probe is a sparse 2 GiB file, and reading it
    would hash two gigabytes for no reason."""

    def __init__(self):
        super().__init__()
        self.uploads = 0

    def __call__(self, args, capture_output=True, text=True):
        if args[1:3] == ["api", "--method"] and args[3] == "POST":
            self.uploads += 1
            return subprocess.CompletedProcess(
                args, 0, json.dumps({"id": 1, "name": "x"}), "")
        return super().__call__(args, capture_output=capture_output, text=text)


def test_put_allows_asset_one_byte_below_github_size_limit(tmp_path, monkeypatch):
    # The cap is "must be less than 2147483648": one byte below it the
    # upload is legal and must proceed. The digest is stubbed: the point
    # here is the size-guard boundary, not hashing two gigabytes.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    monkeypatch.setattr(gh_assets, "file_sha256", lambda path: "0" * 64)
    gh = NoReadUploadGh()
    source = tmp_path / "input"
    source.write_bytes(b"")
    os.truncate(source, 2_147_483_647)
    assert source.stat().st_size == 2_147_483_647
    gh_assets.put("upstream/sha256/aaaa", str(source), immutable=True, runner=gh, sleep=lambda _: None)
    assert gh.uploads == 1


class Sized422UploadGh(RecordingGh):
    """RecordingGh whose uploads die with the exact shape `gh api`
    returns for an over-limit asset: bare stderr, error body on stdout."""

    def __init__(self):
        super().__init__()
        self.uploads = 0

    def __call__(self, args, capture_output=True, text=True):
        if args[1:3] == ["api", "--method"] and args[3] == "POST":
            self.uploads += 1
            return subprocess.CompletedProcess(
                args, 1,
                '{"message":"Validation Failed","errors":[{"resource":"ReleaseAsset",'
                '"code":"custom","field":"size","message":"size must be less than 2147483648"}]}',
                "gh: Validation Failed (HTTP 422)")
        return super().__call__(args, capture_output=capture_output, text=text)


def test_upload_error_includes_github_response_body(tmp_path, monkeypatch):
    # Regression (rc.13-v0.23.6): the failing leg's log showed only
    # `gh: Validation Failed (HTTP 422)` — the field-level detail rides
    # on gh's stdout as the API error body, and the old code threw it
    # away. A failed upload must carry that body in the error, so the
    # next oversize asset names its cause instead of dying cryptically.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = Sized422UploadGh()
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    with pytest.raises(gh_assets.ArchiveError) as excinfo:
        gh_assets.put("upstream/sha256/aaaa", str(source), immutable=True, runner=gh, sleep=lambda _: None)
    assert "size must be less than 2147483648" in str(excinfo.value)
    assert gh.uploads == 1


class BodyRacingUploadGh(RecordingGh):
    """RacingUploadGh with the real `gh api` error shape: the rival's
    upload lands first and ours dies with a bare-stderr 422 whose
    "already exists" lives only in the stdout error body."""

    def __init__(self, rival_bytes):
        super().__init__()
        self.rival_bytes = rival_bytes
        self.uploads = 0

    def __call__(self, args, capture_output=True, text=True):
        if args[1:3] == ["api", "--method"] and args[3] == "POST":
            self.uploads += 1
            if self.uploads == 1:
                url = args[4]
                asset = parse_qs(urlsplit(url).query)["name"][0]
                tag = self._tag_for(int(urlsplit(url).path.split("/releases/")[1].split("/")[0]))
                self.releases.setdefault(tag, {})[asset] = self.rival_bytes
                return subprocess.CompletedProcess(
                    args, 1,
                    '{"message":"Validation Failed","errors":[{"resource":"ReleaseAsset",'
                    '"code":"already_exists","field":"name","message":"name already exists"}]}',
                    "gh: Validation Failed (HTTP 422)")
        return super().__call__(args, capture_output=capture_output, text=text)


def test_put_converges_on_already_exists_reported_in_response_body(tmp_path, monkeypatch):
    # The real `gh api` duplicate error carries "already exists" only in
    # the stdout error body — stderr is the bare `gh: Validation Failed
    # (HTTP 422)` — so the old stderr-only error never matched
    # `_is_already_exists_error` and a lost upload race raised instead of
    # converging on the fresh listing. With the body in the error, a
    # rival asset with our digest is success, as the race tests assume.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = BodyRacingUploadGh(b"pinned bytes")
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    gh_assets.put("upstream/sha256/aaaa", str(source), immutable=True, runner=gh, sleep=lambda _: None)
    assert gh.uploads == 1


# ---------------------------------------------------------------------------
# rc.15 split-brain: duplicate draft releases + diverging resolution
# ---------------------------------------------------------------------------


class DuplicateDraftGh:
    """Fake `gh` modelling the rc.15 ci-archive split: TWO draft releases
    share the tag (racing ensure_release calls minted the second), the
    REST releases list is newest-first, and the by-tag endpoint 404s
    (drafts have no tag ref). The older draft is the one `gh release
    download` resolves to through its GraphQL draft lookup."""

    def __init__(self):
        self.releases = {467687868: {}, 458580629: {}}
        self.uploads = []

    def _rows(self, release_id):
        return [{"id": 1000 + index, "name": name, "size": len(data),
                 "digest": "sha256:" + hashlib.sha256(data).hexdigest()}
                for index, (name, data) in enumerate(self.releases[release_id].items())]

    def __call__(self, args, capture_output=True, text=True):
        assert args[0] == "gh"
        cmd = args[1:]
        if cmd[:2] == ["release", "view"]:
            return subprocess.CompletedProcess(args, 1, "", "HTTP 404: Not Found")
        if cmd[:2] == ["release", "create"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        if cmd[:1] == ["api"]:
            if cmd[1:3] == ["--method", "POST"]:
                url = cmd[3]
                name = parse_qs(urlsplit(url).query)["name"][0]
                source = Path(cmd[cmd.index("--input") + 1])
                release_id = int(urlsplit(url).path.split("/releases/")[1].split("/")[0])
                if name in self.releases[release_id]:
                    return subprocess.CompletedProcess(
                        args, 1, "", "HTTP 422: ReleaseAsset.name already exists")
                self.releases[release_id][name] = source.read_bytes()
                self.uploads.append((release_id, name))
                return subprocess.CompletedProcess(
                    args, 0, json.dumps({"id": 1, "name": name}), "")
            endpoint = cmd[1]
            if "/releases/tags/" in endpoint:
                return subprocess.CompletedProcess(args, 1, "", "HTTP 404: Not Found")
            if "/releases?" in endpoint:
                rows = [{"id": 467687868, "tag_name": "ci-archive", "draft": True},
                        {"id": 458580629, "tag_name": "ci-archive", "draft": True}]
                return subprocess.CompletedProcess(args, 0, json.dumps(rows), "")
            if "/releases/" in endpoint and "/assets" in endpoint:
                release_id = int(endpoint.split("/releases/")[1].split("/")[0])
                return subprocess.CompletedProcess(args, 0, json.dumps(self._rows(release_id)), "")
        raise AssertionError(f"unexpected gh call: {cmd}")


def test_put_uploads_into_the_oldest_duplicate_draft(tmp_path, monkeypatch):
    # Regression (stable release rc.15-v0.23.6, run 47485016451): five
    # draft releases share the tag `ci-archive` (racing ensure_release
    # calls minted duplicates on 2026-11-25 and 2026-12-03), and the
    # code resolved the tag to the NEWEST list entry while `gh release
    # download` resolves it through GraphQL to the OLDEST — so the three
    # repinned digests (uv 0.13.13, liblzma 5.8.5, vulkan-loader-generic
    # 1.4.370) landed in the newer drafts and every download of them
    # died with "no assets match the file pattern". The tag must resolve
    # to one canonical release — the lowest id, which is the draft the
    # GraphQL lookup returns — so uploads and downloads can never split
    # across duplicates again.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = DuplicateDraftGh()
    source = tmp_path / "input"
    source.write_bytes(b"pinned bytes")
    key = "upstream/sha256/aaaa"
    gh_assets.put(key, str(source), immutable=True, runner=gh)
    assert gh.uploads == [(458580629, gh_assets.asset_name_for(key))]
    assert gh_assets.asset_name_for(key) in gh.releases[458580629]
    assert gh_assets.asset_name_for(key) not in gh.releases[467687868]


class SplitBrainDownloadGh:
    """Fake `gh` modelling the rc.15 download split-brain: the REST
    releases list resolves ci-archive to the draft holding the asset,
    while `gh release download` resolves it to an older duplicate that
    does not — and fails with "no assets match the file pattern"."""

    def __init__(self, data):
        self.data = data
        self.downloads = 0  # `gh release download` calls
        self.api_downloads = 0  # by-id asset GETs

    def __call__(self, args, capture_output=True, text=True):
        assert args[0] == "gh"
        cmd = args[1:]
        if cmd[:2] == ["release", "download"]:
            self.downloads += 1
            return subprocess.CompletedProcess(
                args, 1, "", "no assets match the file pattern")
        if cmd[:1] == ["api"]:
            endpoint = cmd[1]
            if "/releases/assets/" in endpoint:
                self.api_downloads += 1
                return subprocess.CompletedProcess(args, 0, self.data, b"")
            if "/releases/tags/" in endpoint:
                return subprocess.CompletedProcess(args, 1, "", "HTTP 404: Not Found")
            if "/releases?" in endpoint:
                rows = [{"id": 111, "tag_name": "ci-archive", "draft": True}]
                return subprocess.CompletedProcess(args, 0, json.dumps(rows), "")
            if "/releases/111/assets" in endpoint:
                rows = [{"id": 7, "name": "upstream__sha256__aaaa", "size": len(self.data),
                         "digest": "sha256:" + hashlib.sha256(self.data).hexdigest()}]
                return subprocess.CompletedProcess(args, 0, json.dumps(rows), "")
        raise AssertionError(f"unexpected gh call: {cmd}")


def test_download_reads_from_the_release_the_listing_resolves(tmp_path, monkeypatch):
    # Regression (stable release rc.15-v0.23.6, run 47485016451): the
    # three repinned digests were visible in the API asset listing but
    # `gh release download` could not see them — it resolves the tag
    # through GraphQL to a different duplicate draft — so the download
    # retried five times over ~6.5 minutes and still failed. A download
    # must read from the same release id the listing and the upload
    # resolve to, by asset id, never through `gh release download`'s
    # own tag resolution.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = SplitBrainDownloadGh(b"pinned bytes")
    target = tmp_path / "out"
    delays = []
    gh_assets.download("upstream/sha256/aaaa", target, expected_size=12,
                       expected_sha256=hashlib.sha256(b"pinned bytes").hexdigest(),
                       runner=gh, sleep=delays.append)
    assert target.read_bytes() == b"pinned bytes"
    assert gh.downloads == 0
    assert gh.api_downloads == 1
    assert delays == []


class BlindViewGh:
    """Fake `gh` modelling the real CLI against a draft archive release:
    `gh release view` 404s — the by-tag endpoint never returns drafts —
    while the releases list sees the draft."""

    def __init__(self):
        self.views = 0
        self.creates = 0
        self.lists = 0

    def __call__(self, args, capture_output=True, text=True):
        assert args[0] == "gh"
        cmd = args[1:]
        if cmd[:2] == ["release", "view"]:
            self.views += 1
            return subprocess.CompletedProcess(args, 1, "", "HTTP 404: Not Found")
        if cmd[:2] == ["release", "create"]:
            self.creates += 1
            return subprocess.CompletedProcess(args, 0, "", "")
        if cmd[:1] == ["api"]:
            endpoint = cmd[1]
            if "/releases?" in endpoint:
                self.lists += 1
                rows = [{"id": 458580629, "tag_name": "ci-archive", "draft": True}]
                return subprocess.CompletedProcess(args, 0, json.dumps(rows), "")
        raise AssertionError(f"unexpected gh call: {cmd}")


def test_ensure_release_does_not_create_when_a_draft_exists():
    # Regression (stable release rc.15-v0.23.6, run 47485016451):
    # ensure_release checked existence with `gh release view`, which
    # 404s on every draft, so every lane that staged an asset minted
    # ANOTHER ci-archive draft with the same tag — five duplicates by
    # rc.15 (2026-11-25: 458580629/630/640; 2026-12-03: 467687867/868).
    # Existence must be checked through the releases list, which is
    # the only endpoint that sees drafts; only a list that shows no
    # release with the tag may create one.
    gh = BlindViewGh()
    assert gh_assets.ensure_release("ci-archive", runner=gh) == "ci-archive"
    assert gh.views == 0
    assert gh.creates == 0
    assert gh.lists >= 1


def test_put_splits_an_object_over_the_asset_cap_and_download_reassembles(tmp_path, monkeypatch):
    # rc.4: the win32 Store MSIX (~2.9 GB) cannot be one GitHub release asset.
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    monkeypatch.setattr(gh_assets, "_PART_BYTES", 10)
    monkeypatch.setattr(gh_assets, "_SPLIT_AT_BYTES", 10)
    gh = FakeGh()
    payload = bytes(range(25))
    source = tmp_path / "Store-ThorBundled-0.24.0-win-x64.msix"
    source.write_bytes(payload)
    key = "releases/tag/rc.5-v0.24.0/Store-ThorBundled-0.24.0-win-x64.msix"
    gh_assets.put(key, str(source), immutable=True, runner=gh, sleep=lambda _: None)
    gh_assets.put(key, str(source), immutable=True, runner=gh, sleep=lambda _: None)  # idempotent
    assert set(gh.releases["ci-archive"]) == {
        gh_assets.asset_name_for(gh_assets.part_key(key, index)) for index in (1, 2, 3)}
    assert gh_assets.get_bytes(key, runner=gh) == payload
    target = tmp_path / "out" / source.name
    gh_assets.download(key, target, expected_size=len(payload),
                       expected_sha256=hashlib.sha256(payload).hexdigest(), runner=gh)
    assert target.read_bytes() == payload


class TransientListingGh:
    """Fake `gh` whose by-tag asset listing drops the connection, then
    succeeds — the Windows bundle assembly died on "unexpected EOF"
    listing assets and the identical retry worked."""

    def __init__(self, data, failures=2, error="unexpected EOF"):
        self.data = data
        self.failures = failures
        self.error = error
        self.listings = 0

    def __call__(self, args, capture_output=True, text=True):
        assert args[0] == "gh"
        cmd = args[1:]
        if cmd[:1] == ["api"]:
            self.listings += 1
            if self.listings <= self.failures:
                return subprocess.CompletedProcess(
                    args, 1, "", f'Get "https://api.github.com/repos/o/r/releases/tags/ci-archive": {self.error}')
            assets = [{"id": 424242, "name": "upstream__sha256__aaaa", "size": len(self.data),
                       "digest": "sha256:" + hashlib.sha256(self.data).hexdigest()}]
            return subprocess.CompletedProcess(args, 0, json.dumps(assets), "")
        raise AssertionError(f"unexpected gh call: {cmd}")


def test_asset_listing_retries_transient_connection_drop(tmp_path, monkeypatch):
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = TransientListingGh(b"pinned bytes", failures=2)
    delays = []
    info = gh_assets.asset_info("upstream/sha256/aaaa", runner=gh, sleep=delays.append)
    assert info == {"size": 12, "sha256": hashlib.sha256(b"pinned bytes").hexdigest()}
    assert gh.listings == 3
    assert len(delays) == 2
    assert 2.0 <= delays[0] <= 4.0
    assert 5.0 <= delays[1] <= 7.0


def test_asset_listing_transient_drop_still_fails_after_bounded_retries(tmp_path, monkeypatch):
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = TransientListingGh(b"pinned bytes", failures=99,
                            error="read tcp: connection reset by peer")
    delays = []
    with pytest.raises(gh_assets.ArchiveError, match="connection reset"):
        gh_assets.asset_info("upstream/sha256/aaaa", runner=gh, sleep=delays.append)
    assert gh.listings == 4
    assert len(delays) == 3


def test_asset_listing_does_not_retry_permanent_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("THOR_ARCHIVE_RELEASE", "ci-archive")
    gh = TransientListingGh(b"pinned bytes", failures=99,
                            error="HTTP 401: Bad credentials")
    delays = []
    with pytest.raises(gh_assets.ArchiveError, match="401"):
        gh_assets.asset_info("upstream/sha256/aaaa", runner=gh, sleep=delays.append)
    assert gh.listings == 1
    assert delays == []
