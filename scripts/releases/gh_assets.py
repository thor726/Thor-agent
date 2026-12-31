"""GitHub Release asset transport for large release-archive objects.

Fase 3 of the R2 -> GitHub migration. The inter-job tag/commit/channel
archive (installers, bundles, receipts) cannot live in the Pages
repository: GitHub Pages sites cap at 1 GB and installer bytes must not
become git objects. Those objects move to GitHub Release assets on this
repository instead; small public files (feeds, channel records, the
Termux APT repo) stay in the Pages worktree via ``scripts.releases.pages``.

One archive release holds every asset for a namespace: the workflow sets
``THOR_ARCHIVE_RELEASE`` (``archive-<tag>`` for tag builds, ``ci-archive``
for commit/channel builds). Asset names are flat, so object keys encode
``/`` as ``__``; keys containing ``__`` are rejected to keep the mapping
reversible. All operations shell out to the ``gh`` CLI (already used by
the release workflow); the runner is injectable so tests never touch the
network.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from typing import Callable
from urllib.parse import quote

from scripts.releases.pages import file_sha256, relative_artifact_path

__all__ = [
    "ArchiveError",
    "asset_info",
    "asset_name_for",
    "download",
    "ensure_release",
    "get_bytes",
    "key_for_asset_name",
    "put",
    "release_tag",
]

Runner = Callable[..., subprocess.CompletedProcess]


class ArchiveError(ValueError):
    """A GitHub Release asset operation failed or violated immutability."""


def release_tag(explicit: str | None = None) -> str:
    tag = explicit or os.environ.get("THOR_ARCHIVE_RELEASE", "")
    if not tag:
        raise ArchiveError(
            "GitHub archive transport requires THOR_ARCHIVE_RELEASE "
            "(the archive release tag, e.g. archive-<tag> or ci-archive)"
        )
    return tag


def asset_name_for(key: str) -> str:
    relative = relative_artifact_path(key)
    if "__" in relative:
        raise ArchiveError(f"Archive key cannot contain '__': {key}")
    return relative.replace("/", "__")


def key_for_asset_name(name: str) -> str:
    return relative_artifact_path(name.replace("__", "/"))


def _run(runner: Runner, args: list[str]) -> subprocess.CompletedProcess:
    result = runner(["gh", *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise ArchiveError(f"gh {' '.join(args[:3])} failed: {result.stderr.strip()}")
    return result


# put() ensures the release per object; without this cache every pinned
# input costs a releases-list lookup on top of its upload — hundreds
# per staging run — and exhausts the installation rate limit (face96b7
# push runs, HTTP 403). Keyed by runner identity like _assets_cache so
# injected fakes never share state. The lock is held across view+create:
# put() runs on a thread pool, and two threads racing to create the same
# release would fail the second create.
_ensured_releases: set[tuple[Runner, str]] = set()
_ensured_lock = threading.Lock()


def ensure_release(tag: str | None = None, *, runner: Runner = subprocess.run,
                   sleep: Callable[[float], None] = time.sleep) -> str:
    """Create the archive release as a draft when missing; return its tag."""
    name = release_tag(tag)
    key = (runner, name)
    with _ensured_lock:
        if key in _ensured_releases:
            return name
        _ensure_release_exists(runner, name, sleep)
        _ensured_releases.add(key)
    return name


def _is_not_found_text(message: str) -> bool:
    """True when `gh` failed because the release does not exist (HTTP 404)."""
    text = message.lower()
    return "404" in text or "not found" in text


def _ensure_release_exists(runner: Runner, name: str,
                           sleep: Callable[[float], None]) -> None:
    """Create the archive release when the list shows no release with the tag.

    The list is the only existence check that sees drafts: `gh release
    view` resolves through the by-tag endpoint, which 404s on every
    draft, so the old view-based check read "draft exists" as "release
    does not exist" and minted ANOTHER ci-archive draft in every lane
    that staged an asset — five duplicates by rc.15-v0.23.6 (run
    47485016451). The probe waits out the same indexing lag as the
    release-id lookup (a draft created a second ago may not list yet),
    so a lagging list never mints a duplicate either; only a list that
    stays empty after the retries may create. A first-ever create still
    costs that ~35s probe — once per archive release.

    rc.7-v0.23.6 (run 46449070764): termux-checks "Verify bionic runtime
    tools" failed in `gh release create ci-archive` with HTTP 403 — the
    lookup had failed on the rate limit, the old code read any lookup
    failure as "release does not exist" and tried to create it, which hit
    the same limit. A rate-limit exhaustion still propagates instead of
    creating; any other lookup failure (auth, bad tag) fails fast
    instead of adding a second failing call.
    """
    if _try_resolve_release_id(name, runner, sleep) is not None:
        return
    _create_release_with_rate_limit_retry(runner, name, sleep)


def _create_release_with_rate_limit_retry(runner: Runner, name: str,
                                          sleep: Callable[[float], None]) -> None:
    """Create the archive release, waiting out an installation rate limit.

    rc.5-v0.23.6 (run 46152351081): three pre-build lanes died creating
    ci-archive with HTTP 403 (API rate limit exceeded) — the create had
    no retry while put()'s upload did. Same growing backoff (30/90/240s
    plus jitter); a non-rate-limit failure raises immediately.
    """
    args = ["release", "create", name, "--draft", "--title", f"CI archive {name}",
            "--notes", "Release staging archive (Fase 3 R2 migration). Not a product release."]
    for attempt in range(4):
        if attempt:
            _rate_limit_delay(runner, attempt - 1, sleep)
        try:
            _run(runner, args)
            return
        except ArchiveError as error:
            if not _is_rate_limit_error(error) or attempt == 3:
                raise


# One asset listing per (runner, tag) serves a whole staging run: listing
# per object costs several API calls per pinned input — hundreds per run —
# and exhausts the installation rate limit (desktop run #8, HTTP 403).
# Keyed by runner identity so injected fakes never share a listing; put()
# keeps the cached listing current after an upload.
_assets_cache: dict[tuple[Runner, str], dict[str, dict]] = {}
_assets_lock = threading.Lock()


def _assets(tag: str, runner: Runner,
            sleep: Callable[[float], None] = time.sleep) -> dict[str, dict]:
    key = (runner, tag)
    with _assets_lock:
        cached = _assets_cache.get(key)
        if cached is None:
            cached = _list_assets(tag, runner, sleep)
            _assets_cache[key] = cached
        return dict(cached)


# A dropped connection on the read-only listing (the Windows bundle
# assembly died on "unexpected EOF" listing assets, then the identical
# retry succeeded): retry a bounded number of times with a short backoff.
# Permanent failures (404, auth) never match these and still raise at once.
_TRANSIENT_LISTING_MARKERS = (
    "unexpected eof", "connection reset", "connection refused",
    "connection closed", "server closed idle connection", "broken pipe",
    "tls handshake timeout", "i/o timeout", "connection timed out",
)
_TRANSIENT_LISTING_BACKOFF_SECONDS = (2.0, 5.0, 10.0)


def _is_transient_listing_error(error: ArchiveError) -> bool:
    text = str(error).lower()
    return any(marker in text for marker in _TRANSIENT_LISTING_MARKERS)


def _list_assets(tag: str, runner: Runner,
                 sleep: Callable[[float], None] = time.sleep) -> dict[str, dict]:
    """List release assets, waiting out a rate limit like the other calls.

    rc.7-v0.23.6 (run 46449070764): the 403 could strike the listing
    itself — the first API call put() makes — and the old code raised
    ArchiveError immediately, before any upload retry could run. A
    transient connection drop on this read-only listing retries the same
    bounded way; it can never duplicate a write.
    """
    for attempt in range(4):
        try:
            return _list_assets_once(tag, runner)
        except ArchiveError as error:
            if attempt >= 3:
                raise
            if _is_rate_limit_error(error):
                _rate_limit_delay(runner, attempt, sleep)
                continue
            if _is_transient_listing_error(error):
                sleep(_TRANSIENT_LISTING_BACKOFF_SECONDS[attempt]
                      + random.uniform(0.0, 2.0))
                continue
            raise


def _find_release_id(tag: str, runner: Runner) -> int | None:
    """The release id for a tag, through the releases list (paginated).

    The by-tag endpoint never returns drafts, so the list is the only way
    to resolve a draft archive release — and the list is newest-first, so
    a single page is not enough once the repo holds more than 100
    releases. One pass only: callers retry rate limits.

    Duplicates decide the id: several draft releases may share one tag
    (rc.15-v0.23.6 run 47485016451: five drafts tagged ci-archive — the
    list-first match resolved uploads to a 2026-12-03 draft while `gh
    release download` resolved the same tag through GraphQL to the
    2026-11-25 draft, so the three repinned digests were invisible to
    every download). The canonical release is the LOWEST id among the
    matches — ids are allocated in creation order, so that is the
    earliest-created duplicate, the one the GraphQL draft lookup
    returns — and it can never change as newer duplicates appear.
    """
    found: int | None = None
    page = 1
    while True:
        listing = runner(["gh", "api", f"repos/{{owner}}/{{repo}}/releases?per_page=100&page={page}"],
                         capture_output=True, text=True)
        if listing.returncode != 0:
            raise ArchiveError(f"gh api releases failed: {listing.stderr.strip()}")
        rows = json.loads(listing.stdout or "[]")
        for row in rows:
            if row.get("tag_name") == tag:
                release_id = row["id"]
                if found is None or release_id < found:
                    found = release_id
        if len(rows) < 100:
            return found
        page += 1


# One release-id lookup per (runner, tag) serves a whole staging run:
# the id never changes for a draft's lifetime, and re-listing per object
# would cost an API call per pinned input on top of the asset listing.
_release_ids: dict[tuple[Runner, str], int] = {}
_release_ids_lock = threading.Lock()


# Retries while a just-created draft is not yet in the releases list:
# the list is eventually indexed, so the first read may predate the
# draft (rc.12-v0.23.6 run 47161995973: win32-x64 staged one second
# after the archive draft was created and died on "archive release not
# found"). Same shape as the pre-dispatch draft check (entrypoint
# PRE_DISPATCH_DRAFT_TRIES / PRE_DISPATCH_DRAFT_DELAY_SECONDS): four
# lookups, doubling sleeps from 5s, ~35s total; a draft that never
# lists still raises.
_ARCHIVE_DRAFT_TRIES = 4
_ARCHIVE_DRAFT_DELAY_SECONDS = 5.0


def _try_resolve_release_id(tag: str, runner: Runner,
                            sleep: Callable[[float], None] = time.sleep) -> int | None:
    """The numeric id of the archive release, or None when it never lists.

    Same retries as _resolve_release_id; the None return lets callers
    that may create the release (ensure_release) tell "not there yet"
    from "never there" without catching the raise.
    """
    key = (runner, tag)
    with _release_ids_lock:
        cached = _release_ids.get(key)
        if cached is not None:
            return cached
        wait = _ARCHIVE_DRAFT_DELAY_SECONDS
        for attempt in range(_ARCHIVE_DRAFT_TRIES):
            try:
                release_id = _find_release_id(tag, runner)
            except ArchiveError as error:
                if not _is_rate_limit_error(error) or attempt == _ARCHIVE_DRAFT_TRIES - 1:
                    raise
                _rate_limit_delay(runner, attempt, sleep)
                continue
            if release_id is not None:
                _release_ids[key] = release_id
                return release_id
            if attempt + 1 < _ARCHIVE_DRAFT_TRIES:
                sleep(wait)
                wait *= 2
        return None


def _resolve_release_id(tag: str, runner: Runner,
                        sleep: Callable[[float], None] = time.sleep) -> int:
    """The numeric id of the archive release, resolved by tag, never by-tag.

    rc.11-v0.23.6 (run 47096746988): `gh release upload ci-archive`
    died with "release not found" while draft 458580629 existed — the
    by-tag endpoint 404s on drafts, and the CLI resolves the release
    through it. The list endpoint always returns drafts, so match
    ``tag_name`` here instead.

    The list is eventually indexed: a draft created moments ago may be
    missing from the first read, so a lookup that finds nothing retries
    with doubling backoff instead of raising at once — rc.12-v0.23.6
    (run 47161995973) died exactly that way, one second after the
    archive draft was created. A rate limit still waits out the reset;
    any other lookup failure raises at once. A draft that never lists
    still raises after the last try.
    """
    release_id = _try_resolve_release_id(tag, runner, sleep)
    if release_id is None:
        raise ArchiveError(f"archive release not found: {tag}")
    return release_id


def _list_assets_once(tag: str, runner: Runner) -> dict[str, dict]:
    result = runner(["gh", "api", f"repos/{{owner}}/{{repo}}/releases/tags/{tag}",
                     "--jq", ".assets"], capture_output=True, text=True)
    if result.returncode == 0:
        return {asset["name"]: asset for asset in json.loads(result.stdout or "[]")}
    if "404" not in result.stderr:
        raise ArchiveError(f"gh api releases/tags/{tag} failed: {result.stderr.strip()}")
    # A draft release has no tag ref yet, so the by-tag endpoint 404s even
    # though the release exists — and every archive release here is a draft.
    # Resolve it through the release list, then read assets by release id;
    # without this, every archived object looks missing and callers fall
    # back to re-downloading from upstream on every run.
    release_id = _find_release_id(tag, runner)
    if release_id is None:
        return {}
    assets: dict[str, dict] = {}
    page = 1
    while True:
        result = runner(["gh", "api",
                         f"repos/{{owner}}/{{repo}}/releases/{release_id}/assets"
                         f"?per_page=100&page={page}"],
                        capture_output=True, text=True)
        if result.returncode != 0:
            raise ArchiveError(
                f"gh api releases/{release_id}/assets failed: {result.stderr.strip()}")
        rows = json.loads(result.stdout or "[]")
        assets.update({asset["name"]: asset for asset in rows})
        if len(rows) < 100:
            return assets
        page += 1


def _digest(asset: dict) -> str | None:
    digest = asset.get("digest") or ""
    return digest.removeprefix("sha256:") if digest.startswith("sha256:") else None


def _fresh_asset(tag: str, asset: str, runner: Runner,
                 sleep: Callable[[float], None] = time.sleep) -> dict | None:
    """A fresh listing's row for `asset`, or None when it is not there.

    Bypasses the cached listing on purpose: the cache predates the race
    that just failed our upload, so only a fresh read can see the rival
    job's asset. A failed listing reads as "not there" so the caller
    falls back to its retry instead of masking the upload error.
    """
    try:
        fresh = _list_assets(tag, runner, sleep)
    except ArchiveError:
        return None
    with _assets_lock:
        if (runner, tag) in _assets_cache:
            _assets_cache[(runner, tag)] = fresh
    return fresh.get(asset)


def asset_info(key: str, *, tag: str | None = None,
               runner: Runner = subprocess.run,
               sleep: Callable[[float], None] = time.sleep) -> dict | None:
    """Return {"size": int, "sha256": str | None} for one object, or None."""
    asset = _assets(release_tag(tag), runner, sleep).get(asset_name_for(key))
    if asset is None:
        return None
    return {"size": asset.get("size"), "sha256": _digest(asset)}


# Retries after a rate-limit failure: the first waits ~30s, then ~90s, then
# ~240s, each plus up to 30s of jitter so a burst of jobs does not retry in
# lockstep. Three retries (four attempts total); a fourth rate-limit failure
# still raises.
_RATE_LIMIT_BACKOFF_SECONDS = (30.0, 90.0, 240.0)
_RATE_LIMIT_JITTER_SECONDS = 30.0


def _is_rate_limit_text(message: str) -> bool:
    """True when `gh` failed on the installation API rate limit (HTTP 403)."""
    return "api rate limit exceeded" in message.lower()


def _is_rate_limit_error(error: ArchiveError) -> bool:
    """True when `gh` failed on the installation API rate limit (HTTP 403)."""
    return _is_rate_limit_text(str(error))


# Waiting out a rate limit: the quota resets at the top of the hour, so a
# fixed backoff is the wrong clock — rc.7 (run 46449070764) exhausted
# 30/90/240s of backoff ~6 minutes in while the reset was ~39 minutes
# away. Sleep until the reset (+ buffer) when it is known and within one
# window; anything further out falls back to the growing backoff and
# re-checks on the next retry.
_RATE_LIMIT_RESET_BUFFER_SECONDS = 10.0
_RATE_LIMIT_MAX_WAIT_SECONDS = 3600.0


def _seconds_until_rate_limit_reset(runner: Runner) -> float | None:
    """Seconds until the core rate-limit window resets, or None.

    `gh api rate_limit` does not consume quota, so it stays readable while
    every other call 403s. Any failure (CLI error, unparseable output)
    returns None and the caller falls back to the fixed backoff — the
    probe must never break the retry it serves.
    """
    try:
        result = runner(["gh", "api", "rate_limit", "--jq", ".resources.core.reset"],
                        capture_output=True, text=True)
    except Exception:
        return None
    if result.returncode != 0:
        return None
    try:
        reset = int(str(result.stdout).strip())
    except (TypeError, ValueError):
        return None
    return max(0.0, reset - time.time())


def _rate_limit_delay(runner: Runner, attempt: int,
                      sleep: Callable[[float], None]) -> float:
    """Sleep before retrying a rate-limited call; return the delay slept."""
    wait = _seconds_until_rate_limit_reset(runner)
    if wait is not None and 0 < wait <= _RATE_LIMIT_MAX_WAIT_SECONDS:
        delay = wait + _RATE_LIMIT_RESET_BUFFER_SECONDS
        sleep(delay)
        return delay
    delay = (_RATE_LIMIT_BACKOFF_SECONDS[min(attempt, len(_RATE_LIMIT_BACKOFF_SECONDS) - 1)]
             + random.uniform(0.0, _RATE_LIMIT_JITTER_SECONDS))
    sleep(delay)
    return delay


# Retries after a transient upload failure (HTTP 404: the release index
# is eventually consistent, so a just-created release or a rival's
# just-landed asset may not be visible yet): short waits, not the
# rate-limit clock. Three retries (four attempts total); a fourth
# transient failure raises.
_UPLOAD_RETRY_BACKOFF_SECONDS = (2.0, 5.0, 10.0)
_UPLOAD_RETRY_JITTER_SECONDS = 2.0
_MAX_UPLOAD_ATTEMPTS = 4


# GitHub caps one release asset at 2 GiB (docs.github.com "About
# releases": "Each file included in a release must be under 2 GiB");
# the upload endpoint validates the declared size up front and rejects
# anything at or above it with HTTP 422 "Validation Failed". rc.13
# (run 47231143019) died exactly that way staging the win32-x64 Store
# MSIX — a full build leg lost to an opaque 422. Refuse locally, with
# the exact size, before any API call is spent.
_GITHUB_RELEASE_ASSET_MAX_BYTES = 2_147_483_648


# An object at/over the per-asset cap (the win32 Store MSIX is ~2.9 GB) is
# staged as ``<key>.part001`` ... slices of this size and reassembled on
# download; the receipt still names the whole object and its digest.
_PART_BYTES = 1_800_000_000
# Split only what one asset cannot hold; smaller objects keep their
# single-asset name exactly as before.
_SPLIT_AT_BYTES = _GITHUB_RELEASE_ASSET_MAX_BYTES


def part_key(key: str, index: int) -> str:
    return f"{key}.part{index:03d}"


def part_count(size: int) -> int:
    return -(-size // _PART_BYTES)


def _check_asset_size(key: str, size: int) -> None:
    """Refuse an asset GitHub cannot accept, before any upload is tried."""
    if size >= _GITHUB_RELEASE_ASSET_MAX_BYTES:
        raise ArchiveError(
            f"Archive asset {key} is {size} bytes, over GitHub's 2 GiB "
            f"per-asset limit ({_GITHUB_RELEASE_ASSET_MAX_BYTES} bytes); "
            "a release asset must be under 2 GiB")


def _upload_retry_delay(attempt: int, sleep: Callable[[float], None]) -> float:
    """Sleep before retrying a transient upload failure; return the delay."""
    delay = (_UPLOAD_RETRY_BACKOFF_SECONDS[min(attempt, len(_UPLOAD_RETRY_BACKOFF_SECONDS) - 1)]
             + random.uniform(0.0, _UPLOAD_RETRY_JITTER_SECONDS))
    sleep(delay)
    return delay


def _is_already_exists_error(error: ArchiveError) -> bool:
    """True when the upload died because the asset name already exists (HTTP 422)."""
    message = str(error).lower()
    return "422" in message and "already exists" in message


def _post_asset(release_id: int, asset: str, source: Path, runner: Runner) -> ArchiveError | None:
    """POST one asset to the release by id; None on success.

    The name rides in the query string, not the filename: callers stage
    every input under the same local name ("input"), and the old `gh
    release upload` named the asset after that basename.
    """
    url = ("https://uploads.github.com/repos/{owner}/{repo}/releases/"
           f"{release_id}/assets?name={quote(asset, safe='')}")
    result = runner(["gh", "api", "--method", "POST", url,
                     "--header", "Content-Type: application/octet-stream",
                     "--input", str(source)], capture_output=True, text=True)
    if result.returncode == 0:
        return None
    # gh prints only "Validation Failed (HTTP 422)" on stderr; the
    # field-level detail rides on stdout as the API error body (e.g.
    # `{"field": "size", "message": "size must be less than
    # 2147483648"}`). The old code threw stdout away, so rc.13's leg died
    # without naming its cause — and a real duplicate's "already exists"
    # lives in that body too, so the stderr-only error never matched the
    # already-exists convergence below. Carry the body in the error.
    detail = (result.stdout or "").strip()
    message = f"gh api upload {asset} failed: {result.stderr.strip()}"
    if detail:
        message = f"{message} ({detail})"
    return ArchiveError(message)


def _delete_asset(asset_id: int, runner: Runner,
                  sleep: Callable[[float], None] = time.sleep) -> None:
    """DELETE one asset by id; a 404 means a rival already deleted it.

    Retried with the same short backoff as uploads: the delete lands on
    the same eventually-consistent release index.
    """
    for attempt in range(_MAX_UPLOAD_ATTEMPTS):
        result = runner(["gh", "api", "--method", "DELETE",
                         f"repos/{{owner}}/{{repo}}/releases/assets/{asset_id}"],
                        capture_output=True, text=True)
        if result.returncode == 0 or _is_not_found_text(result.stderr or ""):
            return
        error = ArchiveError(
            f"gh api delete asset {asset_id} failed: {result.stderr.strip()}")
        if _is_rate_limit_error(error):
            _rate_limit_delay(runner, attempt, sleep)
            continue
        if attempt == _MAX_UPLOAD_ATTEMPTS - 1:
            raise error
        _upload_retry_delay(attempt, sleep)


def _upload_with_retries(release_id: int, key: str, asset: str, source: Path,
                         *, immutable: bool, tag: str, runner: Runner,
                         sleep: Callable[[float], None] = time.sleep) -> None:
    """Upload by release id with bounded retries.

    No --clobber: four parallel lanes used to delete-then-upload the same
    asset into the same draft, and the loser died deleting an asset id a
    rival had already replaced (rc.11 termux). Concurrent uploads of
    identical bytes now converge on the 422 + fresh-listing check instead:
    - 422 already exists: a fresh listing showing our digest is success;
      a listing without the asset is the same indexing lag as a 404;
      a different digest is replaced (delete by asset id, then retry)
      unless the object is immutable.
    - 404: the release or the rival's asset is not visible yet — short
      backoff, retry.
    - rate limit 403: wait until the reset, retry.
    Anything else (auth, a bad key) fails fast.
    """
    rate_limit_retries = 0
    short_retries = 0
    replaced = False
    for attempt in range(_MAX_UPLOAD_ATTEMPTS):
        error = _post_asset(release_id, asset, source, runner)
        if error is None:
            return
        if _is_rate_limit_error(error):
            if attempt == _MAX_UPLOAD_ATTEMPTS - 1:
                raise error
            _rate_limit_delay(runner, rate_limit_retries, sleep)
            rate_limit_retries += 1
            continue
        if _is_already_exists_error(error):
            rival = _fresh_asset(tag, asset, runner, sleep)
            if rival is not None and _digest(rival) == file_sha256(source):
                return
            if rival is None:
                if attempt == _MAX_UPLOAD_ATTEMPTS - 1:
                    raise error
                _upload_retry_delay(short_retries, sleep)
                short_retries += 1
                continue
            if immutable:
                raise ArchiveError(f"Refusing to replace immutable archive object: {key}")
            if replaced:
                raise error
            _delete_asset(rival["id"], runner, sleep)
            replaced = True
            continue
        if _is_not_found_text(str(error)):
            if attempt == _MAX_UPLOAD_ATTEMPTS - 1:
                raise error
            _upload_retry_delay(short_retries, sleep)
            short_retries += 1
            continue
        raise error
    raise ArchiveError(f"gh api upload {asset} failed: upload attempts exhausted")


def put(key: str, file: str, *, immutable: bool = False, tag: str | None = None,
        runner: Runner = subprocess.run,
        sleep: Callable[[float], None] = time.sleep) -> None:
    """Upload one archive object; identical bytes are an idempotent retry.

    An object too large for one release asset is split into ``.partNNN``
    slices (see _PART_BYTES); download() reassembles it."""
    source = Path(file)
    size = source.stat().st_size
    if size < _SPLIT_AT_BYTES:
        _put_one(key, file, immutable=immutable, tag=tag, runner=runner, sleep=sleep)
        return
    with tempfile.TemporaryDirectory() as directory, source.open("rb") as stream:
        for index in range(1, part_count(size) + 1):
            part = Path(directory) / f"part{index:03d}"
            remaining = min(_PART_BYTES, size - (index - 1) * _PART_BYTES)
            with part.open("wb") as out:
                while remaining:
                    chunk = stream.read(min(8 * 1024 * 1024, remaining))
                    if not chunk:
                        raise ArchiveError(f"Archive source shrank while splitting: {key}")
                    out.write(chunk)
                    remaining -= len(chunk)
            _put_one(part_key(key, index), str(part), immutable=immutable, tag=tag,
                     runner=runner, sleep=sleep)
    print(f"OK gh-archive: {key} ({size} bytes in {part_count(size)} parts)")


def _put_one(key: str, file: str, *, immutable: bool = False, tag: str | None = None,
             runner: Runner = subprocess.run,
             sleep: Callable[[float], None] = time.sleep) -> None:
    name = release_tag(tag)
    asset = asset_name_for(key)
    source = Path(file)
    _check_asset_size(key, source.stat().st_size)
    existing = _assets(name, runner, sleep).get(asset)
    if existing is not None:
        if _digest(existing) == file_sha256(source):
            return
        if immutable:
            raise ArchiveError(f"Refusing to replace immutable archive object: {key}")
    ensure_release(name, runner=runner, sleep=sleep)
    # Upload by release id, never by tag, and never with --clobber: `gh
    # release upload <tag>` resolves the release through the by-tag
    # endpoint, which 404s on drafts, and --clobber delete-then-uploads
    # the same asset from four parallel lanes into the same draft. The
    # name rides in the upload URL's query string, so the local filename
    # no longer matters — archive_inputs stages every input as "input".
    release_id = _resolve_release_id(name, runner, sleep)
    _upload_with_retries(release_id, key, asset, source, immutable=immutable,
                         tag=name, runner=runner, sleep=sleep)
    with _assets_lock:
        cached = _assets_cache.get((runner, name))
        if cached is not None:
            cached[asset] = {"name": asset, "size": source.stat().st_size,
                             "digest": "sha256:" + file_sha256(source)}
    print(f"OK gh-archive: {key} ({source.stat().st_size} bytes)")


def _is_transient_download_error(error: ArchiveError) -> bool:
    """True when a failed asset download is worth waiting out.

    rc.3-v0.23.6 (run 46024985528) died on all three of these at once:
    the installation API quota exhausted mid-burst (HTTP 403 rate limit),
    and a rival job's upload replacing the asset between our listing and
    our download (HTTP 404 on the old asset id, or 'no assets match the
    file pattern' while the replacement is still landing). All three
    clear on their own within minutes; anything else (auth, a bad tag, a
    missing release) fails fast instead of sleeping through the backoff.

    rc.5-v0.23.6 (run 46152351081) added a fourth: 'release not found'
    when the release itself does not exist yet because the create in
    another lane failed first (HTTP 403) or has not landed yet. The
    create retries now (see _create_release_with_rate_limit_retry), so
    the release appears within minutes; waiting it out beats failing
    the whole lane.
    """
    message = str(error).lower()
    return ("api rate limit exceeded" in message
            or "no assets match the file pattern" in message
            or "http 404" in message
            or "release not found" in message)


def _download_asset_once(runner: Runner, name: str, asset: str, directory: str,
                         sleep: Callable[[float], None]) -> None:
    """Download one asset from the canonical release, by asset id.

    rc.15-v0.23.6 (run 47485016451): `gh release download <tag>` resolves
    the tag through GraphQL to the earliest-created duplicate draft,
    while the listing and the upload resolve it through the REST list —
    so an asset that only the newer drafts hold failed with "no assets
    match the file pattern" five times in a row. This reads a fresh
    listing of the same release id put() uploads to and fetches the
    asset by id, so upload and download can never resolve to different
    releases. A fresh listing per attempt (not the cached one) sees a
    rival's upload that landed after our snapshot; the bytes land only
    on a successful call, so a failed attempt never leaves a partial
    file behind.
    """
    listing = _list_assets(name, runner, sleep)
    with _assets_lock:
        if (runner, name) in _assets_cache:
            _assets_cache[(runner, name)] = listing
    row = listing.get(asset)
    if row is None:
        raise ArchiveError(f"gh release download {name} failed: no assets match the file pattern")
    asset_id = row["id"]
    result = runner(["gh", "api",
                     f"repos/{{owner}}/{{repo}}/releases/assets/{asset_id}",
                     "--header", "Accept: application/octet-stream"],
                    capture_output=True)
    if result.returncode != 0:
        stderr = result.stderr
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
        raise ArchiveError(f"gh api releases/assets/{asset_id} failed: {(stderr or '').strip()}")
    if not isinstance(result.stdout, (bytes, bytearray)):
        raise ArchiveError(f"gh api releases/assets/{asset_id} failed: non-bytes response")
    (Path(directory) / asset).write_bytes(bytes(result.stdout))


def _download_asset(runner: Runner, name: str, asset: str, directory: str,
                    sleep: Callable[[float], None]) -> None:
    """Download one asset by id, retrying transient failures with backoff.

    The first retry is immediate (the pre-existing behaviour: a rival
    upload usually lands within a second, so the fast race stays fast).
    Later retries wait before each further attempt: a rate-limit failure
    waits until the quota reset (see _rate_limit_delay), any other
    transient failure uses put()'s growing backoff (30/90/240s plus
    jitter); any other failure raises after the immediate retry.
    """
    # Attempts: the initial try, the immediate retry, then one retry per
    # backoff step.
    attempts = 2 + len(_RATE_LIMIT_BACKOFF_SECONDS)
    previous_error: ArchiveError | None = None
    for attempt in range(attempts):
        if attempt >= 2:
            if previous_error is not None and _is_rate_limit_error(previous_error):
                _rate_limit_delay(runner, attempt - 2, sleep)
            else:
                sleep(_RATE_LIMIT_BACKOFF_SECONDS[attempt - 2]
                      + random.uniform(0.0, _RATE_LIMIT_JITTER_SECONDS))
        try:
            _download_asset_once(runner, name, asset, directory, sleep)
            return
        except ArchiveError as error:
            if attempt == 0:
                previous_error = error
                continue  # immediate retry, whatever the failure was
            if not _is_transient_download_error(error) or attempt == attempts - 1:
                raise
            previous_error = error


def get_bytes(key: str, *, tag: str | None = None,
              runner: Runner = subprocess.run,
              sleep: Callable[[float], None] = time.sleep) -> bytes | None:
    """Return the object bytes, or None when the asset does not exist."""
    name = release_tag(tag)
    asset = asset_name_for(key)
    listing = _assets(name, runner, sleep)
    if asset not in listing:
        if asset_name_for(part_key(key, 1)) not in listing:
            return None
        body = b""
        index = 1
        while asset_name_for(part_key(key, index)) in listing:
            part = get_bytes(part_key(key, index), tag=tag, runner=runner, sleep=sleep)
            if part is None:
                return None
            body += part
            index += 1
        return body
    with tempfile.TemporaryDirectory() as directory:
        _download_asset(runner, name, asset, directory, sleep)
        downloaded = Path(directory) / asset
        return downloaded.read_bytes() if downloaded.is_file() else None


def download(key: str, path: Path, *, expected_size: int, expected_sha256: str,
             tag: str | None = None, runner: Runner = subprocess.run,
             sleep: Callable[[float], None] = time.sleep) -> None:
    """Download one object and verify size + sha256 before landing it."""
    name = release_tag(tag)
    asset = asset_name_for(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    if expected_size >= _SPLIT_AT_BYTES and asset not in _assets(name, runner, sleep):
        # Staged split (see put): fetch each slice, reassemble, then the
        # whole-object size + digest below bind the result.
        with tempfile.TemporaryDirectory(dir=path.parent) as directory:
            assembled = Path(directory) / "assembled"
            digest = hashlib.sha256()
            total = 0
            with assembled.open("wb") as out:
                for index in range(1, part_count(expected_size) + 1):
                    part_size = min(_PART_BYTES, expected_size - (index - 1) * _PART_BYTES)
                    part_asset = asset_name_for(part_key(key, index))
                    _download_asset(runner, name, part_asset, directory, sleep)
                    part = Path(directory) / part_asset
                    if not part.is_file() or part.stat().st_size != part_size:
                        raise ArchiveError(f"Archive part size mismatch: {part_key(key, index)}")
                    with part.open("rb") as stream:
                        while chunk := stream.read(8 * 1024 * 1024):
                            digest.update(chunk)
                            total += len(chunk)
                            out.write(chunk)
                    part.unlink()
            if total != expected_size or digest.hexdigest() != expected_sha256:
                raise ArchiveError(f"Archive digest mismatch: {key}")
            assembled.replace(path)
        return
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        # A concurrent run's upload can replace the asset between
        # listing and download (HTTP 404 on the old asset id);
        # _download_asset re-lists fresh and retries that immediately,
        # and waits out a rate-limit storm or a replacement still
        # landing. Size + sha256 below still bind the bytes that land.
        _download_asset(runner, name, asset, directory, sleep)
        downloaded = Path(directory) / asset
        if not downloaded.is_file():
            raise ArchiveError(f"Archive asset missing after download: {key}")
        if downloaded.stat().st_size != expected_size:
            raise ArchiveError(f"Archive size mismatch: {key}")
        if file_sha256(downloaded) != expected_sha256:
            raise ArchiveError(f"Archive digest mismatch: {key}")
        downloaded.replace(path)
