"""Host the universal Windows bundle as one public file outside GitHub.

The bundle (~4.7 GB) fits no GitHub surface as a single file (release asset
< 2 GiB, Pages git file < 100 MB), and App Installer fetches the descriptor's
MainBundle Uri as one whole file. The bytes therefore live in a public
Hugging Face dataset; descriptors pin the immutable revision URL
``.../resolve/<commit>/<path>`` and every pointer is written only after the
hosted bytes read back publicly with the receipt's size and sha256.

The transport is injectable: production uses :class:`HuggingFaceTransport`
(stdlib only: preupload, Git LFS batch upload, NDJSON commit), tests use a
fake and never touch the real account.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_DATASET = "thoragent29/thor-agent-releases"
HOST = "https://huggingface.co"
_DATASET = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*")
_REVISION = re.compile(r"[a-f0-9]{40}")
_SHA256 = re.compile(r"[a-f0-9]{64}")
_PATH = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./+-]*\.msixbundle")


class BundleHostError(ValueError):
    """The hosted bundle is absent, differs from its receipt, or unverifiable."""


def dataset() -> str:
    name = os.environ.get("THOR_BUNDLE_HOST_DATASET") or DEFAULT_DATASET
    if not _DATASET.fullmatch(name):
        raise BundleHostError(f"Invalid bundle host dataset: {name!r}")
    return name


def hosted_url(path: str, revision: str, *, repo: str | None = None) -> str:
    repo = repo or dataset()
    if not _DATASET.fullmatch(repo) or not _REVISION.fullmatch(revision or ""):
        raise BundleHostError("Hosted bundle URL needs a dataset and an immutable revision")
    _require_path(path)
    return f"{HOST}/datasets/{repo}/resolve/{revision}/{path}"


def parse_hosted_url(url: object) -> tuple[str, str, str]:
    """Return (dataset, revision, path) for a pinned hosted bundle URL."""
    if not isinstance(url, str):
        raise BundleHostError("Hosted bundle URL is not text")
    match = re.fullmatch(
        r"https://huggingface\.co/datasets/([^/]+/[^/]+)/resolve/([a-f0-9]{40})/(.+)", url)
    if not match or not _DATASET.fullmatch(match[1]):
        raise BundleHostError(f"Not an immutable hosted bundle URL: {url!r}")
    _require_path(match[3])
    return match[1], match[2], match[3]


def is_hosted_url(url: object) -> bool:
    try:
        parse_hosted_url(url)
    except BundleHostError:
        return False
    return True


def _require_path(path: str) -> None:
    if (not isinstance(path, str) or not _PATH.fullmatch(path)
            or ".." in path.split("/") or "//" in path):
        raise BundleHostError(f"Invalid hosted bundle path: {path!r}")


def _require_receipt(size: object, sha256: object) -> None:
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise BundleHostError("Hosted bundle receipt has no positive size")
    if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
        raise BundleHostError("Hosted bundle receipt has no sha256")


class HuggingFaceTransport:
    """Real transport. ``opener`` is injectable for unit tests of the wire shape."""

    def __init__(self, *, repo: str | None = None, token: str | None = None,
                 opener=None, timeout: int = 120):
        self.repo = repo or dataset()
        if not _DATASET.fullmatch(self.repo):
            raise BundleHostError(f"Invalid bundle host dataset: {self.repo!r}")
        self.token = token if token is not None else os.environ.get("HF_TOKEN", "")
        self.opener = opener or urllib.request.urlopen
        self.timeout = timeout

    # -- HTTP plumbing -----------------------------------------------------
    def _request(self, method: str, url: str, *, body=None, headers=None,
                 auth: bool = False, timeout: int | None = None):
        request = urllib.request.Request(url, data=body, method=method)
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        if auth:
            if not self.token:
                raise BundleHostError(
                    "HF_TOKEN is not configured; the bundle host upload cannot run "
                    "(store the Hugging Face write token as the HF_TOKEN CI secret)")
            request.add_header("Authorization", f"Bearer {self.token}")
        try:
            return self.opener(request, timeout=timeout or self.timeout)
        except urllib.error.HTTPError as error:
            detail = error.read(500).decode("utf-8", "replace") if error.fp else ""
            raise BundleHostError(
                f"Bundle host {method} {url} failed: HTTP {error.code} {detail}".strip()) from error
        except OSError as error:
            raise BundleHostError(f"Bundle host {method} {url} failed: {error}") from error

    def _json(self, method: str, url: str, payload=None, *, auth: bool = False):
        body = None if payload is None else json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"} if body is not None else {}
        with self._request(method, url, body=body, headers=headers, auth=auth) as response:
            raw = response.read()
        try:
            return json.loads(raw) if raw else {}
        except ValueError as error:
            raise BundleHostError(f"Bundle host {method} {url} returned non-JSON") from error

    # -- transport interface ------------------------------------------------
    def lookup(self, path: str) -> dict | None:
        """Current main-branch facts for ``path``: revision, size, sha256."""
        _require_path(path)
        rows = self._json("POST", f"{HOST}/api/datasets/{self.repo}/paths-info/main",
                          {"paths": [path], "expand": True})
        if not rows:
            return None
        row = rows[0] if isinstance(rows, list) else {}
        lfs = row.get("lfs") or {}
        info = self._json("GET", f"{HOST}/api/datasets/{self.repo}")
        revision = info.get("sha") if isinstance(info, dict) else None
        if not _REVISION.fullmatch(revision or ""):
            raise BundleHostError("Bundle host dataset revision is unavailable")
        return {"revision": revision, "size": lfs.get("size", row.get("size")),
                "sha256": lfs.get("oid")}

    def upload(self, file: Path, path: str, size: int, sha256: str) -> str:
        """Upload the whole bundle and commit it; return the commit revision."""
        _require_path(path)
        _require_receipt(size, sha256)
        with file.open("rb") as handle:
            sample = base64.b64encode(handle.read(512)).decode("ascii")
        preupload = self._json(
            "POST", f"{HOST}/api/datasets/{self.repo}/preupload/main",
            {"files": [{"path": path, "sample": sample, "size": size}]}, auth=True)
        modes = [row.get("uploadMode") for row in preupload.get("files", [])
                 if isinstance(row, dict)]
        if modes and modes[0] not in ("lfs", "regular"):
            raise BundleHostError(
                f"Bundle host asks for upload mode {modes[0]!r}; only LFS is supported")
        batch = self._json(
            "POST", f"{HOST}/datasets/{self.repo}.git/info/lfs/objects/batch",
            {"operation": "upload", "transfers": ["basic"],
             "ref": {"name": "refs/heads/main"}, "hash_algo": "sha256",
             "objects": [{"oid": sha256, "size": size}]}, auth=True)
        objects = batch.get("objects") or []
        if len(objects) != 1 or objects[0].get("oid") != sha256:
            raise BundleHostError("Bundle host LFS batch did not admit the bundle object")
        actions = objects[0].get("actions") or {}
        if objects[0].get("error"):
            raise BundleHostError(f"Bundle host LFS batch refused the bundle: {objects[0]['error']}")
        upload = actions.get("upload")
        if upload:
            href = upload.get("href")
            if not href:
                raise BundleHostError("Bundle host LFS upload has no target URL")
            headers = dict(upload.get("header") or {})
            headers["Content-Length"] = str(size)
            with file.open("rb") as handle:
                with self._request("PUT", href, body=handle, headers=headers,
                                   timeout=3600) as response:
                    response.read()
            verify = actions.get("verify")
            if verify and verify.get("href"):
                # LFS verify carries its own auth header; without it HF 401s.
                headers = dict(verify.get("header") or {})
                headers["Content-Type"] = "application/json"
                body = json.dumps({"oid": sha256, "size": size}).encode()
                with self._request("POST", verify["href"], body=body,
                                   headers=headers) as response:
                    response.read()
        parent = self._json("GET", f"{HOST}/api/datasets/{self.repo}", auth=True)
        lines = [
            {"key": "header", "value": {
                "summary": f"Host Windows bundle {path}",
                "description": f"size {size} sha256 {sha256}",
                **({"parentCommit": parent["sha"]} if _REVISION.fullmatch(parent.get("sha") or "") else {})}},
            {"key": "lfsFile", "value": {"path": path, "algo": "sha256",
                                          "oid": sha256, "size": size}},
        ]
        body = ("\n".join(json.dumps(line) for line in lines) + "\n").encode()
        with self._request(
                "POST", f"{HOST}/api/datasets/{self.repo}/commit/main", body=body,
                headers={"Content-Type": "application/x-ndjson"}, auth=True) as response:
            committed = json.loads(response.read() or b"{}")
        revision = committed.get("commitOid") or committed.get("oid") or committed.get("sha")
        if not _REVISION.fullmatch(revision or ""):
            found = self.lookup(path)
            revision = found["revision"] if found else None
        if not _REVISION.fullmatch(revision or ""):
            raise BundleHostError("Bundle host commit returned no revision")
        return revision

    def probe(self, url: str) -> dict:
        """Public read-back: HEAD facts plus a one-byte Range GET, no token."""
        repo, revision, path = parse_hosted_url(url)
        with self._request("HEAD", url) as response:
            headers = {key.lower(): value for key, value in response.headers.items()}
            status = response.status
        if status != 200:
            raise BundleHostError(f"Hosted bundle HEAD returned HTTP {status}: {url}")
        size = headers.get("x-linked-size") or headers.get("content-length")
        # Only X-Linked-Etag carries the LFS sha256. urllib follows the
        # resolver redirect to the CDN, whose plain ETag is the Xet hash --
        # also 64 hex, but not the receipt sha256 -- so it must never be
        # trusted here; without X-Linked-Etag the paths-info fallback below
        # reads the pinned revision's lfs oid instead.
        etag = (headers.get("x-linked-etag") or "").strip().strip('"')
        sha256 = etag.removeprefix("W/").strip('"') if _SHA256.fullmatch(
            etag.removeprefix("W/").strip('"')) else None
        if sha256 is None:
            rows = self._json("POST", f"{HOST}/api/datasets/{repo}/paths-info/{revision}",
                              {"paths": [path], "expand": True})
            lfs = (rows[0].get("lfs") or {}) if rows else {}
            sha256 = lfs.get("oid")
            size = size or lfs.get("size")
        with self._request("GET", url, headers={"Range": "bytes=0-0"}) as response:
            first = response.read(2)
            range_status = response.status
            content_range = response.headers.get("Content-Range", "")
        total = content_range.rsplit("/", 1)[-1] if "/" in content_range else None
        return {"size": int(size) if str(size).isdigit() else None,
                "sha256": sha256,
                "range_ok": range_status == 206 and len(first) == 1
                and str(total).isdigit()}


_transport_factory = None


def configured_transport():
    if _transport_factory is not None:
        return _transport_factory()
    return HuggingFaceTransport()


def verify_public(url: str, size: int, sha256: str, *, transport=None) -> str:
    """Prove the pinned URL serves the receipt bytes publicly (HEAD/Range)."""
    parse_hosted_url(url)
    _require_receipt(size, sha256)
    transport = transport or configured_transport()
    facts = transport.probe(url)
    if facts.get("size") != size:
        raise BundleHostError(
            f"Hosted bundle size mismatch at {url}: {facts.get('size')} != receipt {size}")
    if facts.get("sha256") != sha256:
        raise BundleHostError(
            f"Hosted bundle sha256 mismatch at {url}: {facts.get('sha256')} != receipt {sha256}")
    if not facts.get("range_ok"):
        raise BundleHostError(f"Hosted bundle does not serve Range requests: {url}")
    return url


def ensure_hosted(path: str, size: int, sha256: str, *, file: Path | None = None,
                  transport=None) -> str:
    """Return the immutable hosted URL for the receipt bytes, uploading first
    when the host does not already carry exactly those bytes at ``path``.

    A path already occupied by different bytes is refused: hosted paths are
    receipt-bound identities, never overwritten. The public read-back runs
    before returning, so callers may write their pointer immediately after.
    """
    _require_path(path)
    _require_receipt(size, sha256)
    transport = transport or configured_transport()
    repo = getattr(transport, "repo", None) or dataset()
    existing = transport.lookup(path)
    if existing is not None:
        if existing.get("size") != size or existing.get("sha256") != sha256:
            raise BundleHostError(
                f"Hosted bundle path {path} already carries different bytes "
                f"(size {existing.get('size')}, sha256 {existing.get('sha256')}); "
                "refusing to overwrite a receipt-bound path")
        return verify_public(hosted_url(path, existing["revision"], repo=repo),
                             size, sha256, transport=transport)
    if file is None:
        raise BundleHostError(
            f"Bundle is not hosted at {path} and no local bytes were supplied to upload")
    file = Path(file)
    if file.stat().st_size != size:
        raise BundleHostError(f"Local bundle size differs from its receipt: {path}")
    with file.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    if digest != sha256:
        raise BundleHostError(f"Local bundle sha256 differs from its receipt: {path}")
    revision = transport.upload(file, path, size, sha256)
    return verify_public(hosted_url(path, revision, repo=repo), size, sha256,
                         transport=transport)
