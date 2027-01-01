"""Bundle host: upload whole, read back publicly, only then name it."""
import hashlib
import io
import json

import pytest

from scripts.releases import bundle_host
from tests.scripts.release_fakes import DiskFakeBundleHost

PATH = "releases/tag/rc.1-v1.2.3/ThorBundled-1.2.3.0-win.msixbundle"


def _bundle(tmp_path, body=b"bundle bytes"):
    file = tmp_path / "ThorBundled-1.2.3.0-win.msixbundle"
    file.write_bytes(body)
    return file, len(body), hashlib.sha256(body).hexdigest()


def test_ensure_hosted_uploads_then_reads_back_before_returning(tmp_path):
    file, size, sha256 = _bundle(tmp_path)
    fake = DiskFakeBundleHost(tmp_path / "host")
    url = bundle_host.ensure_hosted(PATH, size, sha256, file=file, transport=fake)
    repo, revision, path = bundle_host.parse_hosted_url(url)
    assert (repo, path) == (bundle_host.DEFAULT_DATASET, PATH)
    assert revision != "main"
    assert fake.uploads == [PATH]
    assert fake.probes == [url]
    # A second ensure finds the same receipt-bound bytes: no re-upload, the
    # same immutable URL (deterministic across qualification retries).
    assert bundle_host.ensure_hosted(PATH, size, sha256, transport=fake) == url
    assert fake.uploads == [PATH]


def test_ensure_hosted_refuses_mismatch_and_missing_bytes(tmp_path):
    file, size, sha256 = _bundle(tmp_path)
    fake = DiskFakeBundleHost(tmp_path / "host")
    with pytest.raises(ValueError, match="not hosted"):
        bundle_host.ensure_hosted(PATH, size, sha256, transport=fake)
    with pytest.raises(ValueError, match="size differs"):
        bundle_host.ensure_hosted(PATH, size + 1, sha256, file=file, transport=fake)
    with pytest.raises(ValueError, match="sha256 differs"):
        bundle_host.ensure_hosted(PATH, size, "0" * 64, file=file, transport=fake)
    bundle_host.ensure_hosted(PATH, size, sha256, file=file, transport=fake)
    other, other_size, other_sha = _bundle(tmp_path, b"other bundle bytes!")
    with pytest.raises(ValueError, match="different bytes"):
        bundle_host.ensure_hosted(PATH, other_size, other_sha, file=other, transport=fake)


def test_verify_public_rejects_size_hash_and_range_mismatch(tmp_path):
    file, size, sha256 = _bundle(tmp_path)
    fake = DiskFakeBundleHost(tmp_path / "host")
    url = bundle_host.ensure_hosted(PATH, size, sha256, file=file, transport=fake)
    with pytest.raises(ValueError, match="size mismatch"):
        bundle_host.verify_public(url, size + 1, sha256, transport=fake)
    with pytest.raises(ValueError, match="sha256 mismatch"):
        bundle_host.verify_public(url, size, "0" * 64, transport=fake)
    fake.corrupt_probe = True
    with pytest.raises(ValueError, match="sha256 mismatch"):
        bundle_host.verify_public(url, size, sha256, transport=fake)
    fake.corrupt_probe = False
    original_probe = fake.probe
    fake.probe = lambda _url: {"size": size, "sha256": sha256, "range_ok": False}
    with pytest.raises(ValueError, match="Range"):
        bundle_host.verify_public(url, size, sha256, transport=fake)
    fake.probe = original_probe


def test_hosted_url_must_pin_a_revision_and_a_bundle_path():
    revision = "a" * 40
    assert bundle_host.is_hosted_url(bundle_host.hosted_url(PATH, revision))
    for bad in (
        f"https://huggingface.co/datasets/{bundle_host.DEFAULT_DATASET}/resolve/main/{PATH}",
        f"https://huggingface.co/datasets/{bundle_host.DEFAULT_DATASET}/resolve/{revision}/../x.msixbundle",
        f"https://example.com/datasets/{bundle_host.DEFAULT_DATASET}/resolve/{revision}/{PATH}",
        "https://thor726.github.io/thor-agent-releases/" + PATH,
        None,
    ):
        assert not bundle_host.is_hosted_url(bad)


class _Response(io.BytesIO):
    def __init__(self, body=b"{}", headers=None, status=200):
        super().__init__(body)
        self.headers = headers or {}
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


def test_real_transport_wire_shape_and_token_requirement(tmp_path, monkeypatch):
    file, size, sha256 = _bundle(tmp_path)
    calls = []

    def opener(request, timeout=None):
        body = request.data.read() if hasattr(request.data, "read") else request.data
        calls.append((request.method, request.full_url, body,
                      dict(request.header_items())))
        url = request.full_url
        if url.endswith("/preupload/main"):
            return _Response(json.dumps({"files": [{"path": PATH, "uploadMode": "lfs"}]}).encode())
        if url.endswith("/info/lfs/objects/batch"):
            return _Response(json.dumps({"objects": [{"oid": sha256, "size": size, "actions": {
                "upload": {"href": "https://cdn.example/upload", "header": {}},
                "verify": {"href": "https://cdn.example/verify", "header": {"Authorization": "Bearer lfs-verify"}}}}]}).encode())
        if url == "https://cdn.example/upload":
            assert body == file.read_bytes()
            return _Response(b"")
        if url == "https://cdn.example/verify":
            assert dict(request.header_items()).get("Authorization") == "Bearer lfs-verify"
            return _Response(b"{}")
        if url.endswith("/commit/main"):
            lines = [json.loads(line) for line in body.decode().splitlines()]
            assert lines[0]["key"] == "header"
            assert lines[1] == {"key": "lfsFile", "value": {
                "path": PATH, "algo": "sha256", "oid": sha256, "size": size}}
            return _Response(json.dumps({"commitOid": "b" * 40}).encode())
        if url.endswith(f"/api/datasets/{bundle_host.DEFAULT_DATASET}"):
            return _Response(json.dumps({"sha": "c" * 40}).encode())
        raise AssertionError(url)

    transport = bundle_host.HuggingFaceTransport(token="fixture-token", opener=opener)
    assert transport.upload(file, PATH, size, sha256) == "b" * 40
    methods = [(method, url.rsplit("/", 2)[-2:]) for method, url, _body, _headers in calls]
    assert [method for method, _ in methods] == ["POST", "POST", "PUT", "POST", "GET", "POST"]
    assert all(headers.get("Authorization") == "Bearer fixture-token"
               for _m, url, _b, headers in calls if "huggingface.co" in url)

    monkeypatch.delenv("HF_TOKEN", raising=False)
    with pytest.raises(ValueError, match="HF_TOKEN is not configured"):
        bundle_host.HuggingFaceTransport(opener=opener).upload(file, PATH, size, sha256)


def test_real_transport_probe_reads_head_and_range(tmp_path):
    revision = "d" * 40
    url = bundle_host.hosted_url(PATH, revision)
    sha256 = "e" * 64

    def opener(request, timeout=None):
        if request.method == "HEAD":
            return _Response(b"", {"X-Linked-Size": "123", "X-Linked-Etag": f'"{sha256}"',
                                   "Accept-Ranges": "bytes"})
        assert request.headers.get("Range") == "bytes=0-0"
        return _Response(b"x", {"Content-Range": "bytes 0-0/123"}, status=206)

    transport = bundle_host.HuggingFaceTransport(token="", opener=opener)
    assert transport.probe(url) == {"size": 123, "sha256": sha256, "range_ok": True}
    assert bundle_host.verify_public(url, 123, sha256, transport=transport) == url


def test_real_transport_probe_ignores_cdn_etag_after_redirect():
    # urllib follows the resolver 302 to the CDN: X-Linked-* headers are
    # gone and the plain ETag is the Xet hash, not the LFS sha256. The
    # probe must fall back to paths-info at the pinned revision instead of
    # reporting the Xet hash as a sha256 mismatch (canary 2027-01-01).
    revision = "d" * 40
    url = bundle_host.hosted_url(PATH, revision)
    sha256 = "e" * 64
    xet_hash = "f" * 64

    def opener(request, timeout=None):
        if request.method == "HEAD":
            return _Response(b"", {"ETag": f'"{xet_hash}"',
                                   "Content-Length": "123",
                                   "Accept-Ranges": "bytes"})
        if f"/paths-info/{revision}" in request.full_url:
            return _Response(json.dumps(
                [{"path": PATH, "size": 123,
                  "lfs": {"oid": sha256, "size": 123},
                  "xetHash": xet_hash}]).encode())
        assert request.headers.get("Range") == "bytes=0-0"
        return _Response(b"x", {"Content-Range": "bytes 0-0/123"}, status=206)

    transport = bundle_host.HuggingFaceTransport(token="", opener=opener)
    assert transport.probe(url) == {"size": 123, "sha256": sha256, "range_ok": True}
    assert bundle_host.verify_public(url, 123, sha256, transport=transport) == url
