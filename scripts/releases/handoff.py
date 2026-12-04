"""Transfer immutable release files through the GitHub archive without publishing a feed.

The transport is GitHub Release assets (scripts.releases.gh_assets),
selected by THOR_ARCHIVE_RELEASE; receipts, keys and validation are
unchanged from the earlier object-store era. Fetches may instead read
from the public Pages origin when a public base is given.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import tempfile
from pathlib import Path, PurePosixPath

from scripts.releases import gh_assets, pages
from scripts.releases.semver import is_release_version


class MissingReceipt(ValueError):
    """A missing receipt is incomplete work, not a corrupt receipt."""


def validate_identity(tag: str, commit: str, name: str) -> None:
    # Stable attempts stage and fetch under their attempt ref, so the receipt
    # identity admits rc.N-vX.Y.Z beside plain (and canary) vX.Y.Z tags.
    from scripts.releases.versioning import parse_attempt_ref

    if (not isinstance(tag, str)
            or not ((tag.startswith("v") and is_release_version(tag[1:])) or parse_attempt_ref(tag))
            or not re.fullmatch(r"[a-f0-9]{40}", commit or "")
            or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name or "")):
        raise ValueError("Invalid release handoff identity")


def validate_commit_identity(commit: str, name: str) -> None:
    """Identity for commit-only handoffs: no tag, an exact full SHA."""
    if (not pages.is_full_sha(commit)
            or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name or "")):
        raise ValueError("Invalid commit handoff identity")


def validate_receipt_files(receipt: dict) -> list[dict]:
    """Shared receipt-body rules: non-empty unique paths, int sizes, digests."""
    files = receipt.get("files")
    if not isinstance(files, list) or not files:
        raise ValueError("No files in release handoff")
    seen = set()
    for row in files:
        if not isinstance(row, dict):
            raise ValueError("Invalid release file receipt")
        path = pages.relative_artifact_path(row.get("path"))
        if path.casefold() in seen:
            raise ValueError("Duplicate release artifact path")
        seen.add(path.casefold())
        if (type(row.get("size")) is not int or row["size"] < 0
                or not re.fullmatch(r"[a-f0-9]{64}", row.get("sha256", ""))):
            raise ValueError("Invalid release file size or digest")
    return files


def receipt_name(name: str) -> str:
    return f"handoff-{name}.json"


# Windows signing facts: the packager signs a Windows package exactly when
# the Azure Trusted Signing vars are set (batch-sign-binaries.mjs
# azureSigningConfigured, stage-msixbundle.mjs). The guard in
# desktop-bundled-release.yml rejects a partial set before any build stages,
# so a staged receipt only ever sees all set or all empty — and a receipt
# staged without the vars is an unsigned build by policy, not a guess.
def azure_signing_configured(env=os.environ) -> bool:
    return bool(
        env.get("AZURE_SIGN_ENDPOINT")
        and env.get("AZURE_SIGN_ACCOUNT")
        and env.get("AZURE_SIGN_PROFILE")
    )


# macOS signing facts: the packager signs a macOS package exactly when the
# Apple credentials are set (CSC_LINK drives electron-builder's Developer ID
# signing; the API key drives afterSign notarization). The guard in
# desktop-bundled-release.yml rejects a partial set before any build stages,
# so a staged receipt only ever sees all set or all empty — and a receipt
# staged without the vars is an unsigned build by policy, not a guess.
APPLE_SIGNING_VARS = ("CSC_LINK", "CSC_KEY_PASSWORD", "APPLE_API_KEY_P8",
                      "APPLE_API_KEY_ID", "APPLE_API_ISSUER")


def apple_signing_configured(env=os.environ) -> bool:
    return all(env.get(name) for name in APPLE_SIGNING_VARS)


def apple_signing_missing(env=os.environ) -> list[str]:
    return [name for name in APPLE_SIGNING_VARS if not env.get(name)]


def _darwin_signed_field(name: str, selected: dict[str, Path]) -> bool | None:
    """`signed` for a macOS receipt: whether the receipt's DMG/ZIP packages
    were Developer ID-signed by the build. None when the receipt is not
    macOS, or when it carries no signable macOS package."""
    if not name.startswith("darwin-"):
        return None
    if not any(path.endswith((".dmg", ".zip")) for path in selected):
        return None
    return apple_signing_configured()


def _signed_field(name: str, selected: dict[str, Path]) -> bool | None:
    """`signed` for a receipt: the platform's signing claim, or None when
    the receipt names no signable package for its platform."""
    signed = _windows_signed_field(name, selected)
    return _darwin_signed_field(name, selected) if signed is None else signed


def _windows_signed_field(name: str, selected: dict[str, Path]) -> bool | None:
    """`signed` for a Windows receipt: whether the receipt's non-Store
    packages were Authenticode-signed by the build. None when the receipt is
    not Windows (macOS/Termux signing is not Azure, so no claim is recorded
    for them), or when it carries no signable Windows package — a Store-only
    receipt describes no sideloadable bytes, so it records no claim."""
    if not (name.startswith("win32-") or name.startswith("windows-")):
        return None
    if not any(path.endswith((".msix", ".msixbundle"))
               and not PurePosixPath(path).name.startswith("Store-")
               for path in selected):
        return None
    return azure_signing_configured()


def validate_receipt(receipt: dict, tag: str, commit: str, name: str) -> list[dict]:
    validate_identity(tag, commit, name)
    if (not isinstance(receipt, dict) or receipt.get("schema") != 1
            or receipt.get("tag") != tag or receipt.get("commit") != commit or receipt.get("name") != name):
        raise ValueError("Release handoff identity mismatch")
    return validate_receipt_files(receipt)


def validate_commit_receipt(receipt: dict, commit: str, name: str) -> list[dict]:
    """Schema-2 receipts bind the files to a commit with no tag anywhere."""
    validate_commit_identity(commit, name)
    if (not isinstance(receipt, dict) or receipt.get("schema") != 2
            or receipt.get("commit") != commit or receipt.get("name") != name
            or "tag" in receipt):
        raise ValueError("Commit handoff identity mismatch")
    return validate_receipt_files(receipt)


def _select_files(root: Path, includes: list[str]) -> dict[str, Path]:
    """Shared stage selector: pattern matching, symlink/escape rejection."""
    root = root.resolve()
    selected = {}
    for pattern in includes:
        matched = [p for p in root.glob(pattern) if p.is_file()]
        if not matched:
            raise ValueError(f"No files match release handoff pattern: {pattern}")
        for file in matched:
            if file.is_symlink() or not file.resolve().is_relative_to(root):
                raise ValueError("Release artifact path escapes its build root")
            selected[file.relative_to(root).as_posix()] = file
    return selected


def _receipt_file_rows(selected: dict[str, Path]) -> list[dict]:
    return [{"path": pages.relative_artifact_path(path), "size": file.stat().st_size, "sha256": pages.file_sha256(file)}
            for path, file in sorted(selected.items())]


def channel_prefix(request: dict) -> str:
    """A channel build is an allocation, never a source SHA alias."""
    from thor_cli.release_channels import build_prefix, validate_request
    return build_prefix(validate_request(request)["buildId"])


def validate_channel_receipt(receipt: dict, request: dict, name: str) -> list[dict]:
    channel_prefix(request)
    validate_commit_identity(request["commit"], name)
    if (not isinstance(receipt, dict) or receipt.get("schema") != 3
            or receipt.get("request") != request or receipt.get("commit") != request["commit"]
            or receipt.get("name") != name or "tag" in receipt):
        raise ValueError("Channel handoff request identity mismatch")
    return validate_receipt_files(receipt)


def _prefix(receipt: dict) -> str:
    if "request" in receipt:
        return channel_prefix(receipt["request"])
    return (pages.staging_key_for(receipt["tag"], "") if "tag" in receipt
            else pages.commit_prefix_for(receipt["commit"]))


def _put(key: str, file: str, tag: str) -> None:
    # Without THOR_ARCHIVE_RELEASE, gh_assets raises ArchiveError via
    # release_tag() — a clear configuration error, never a silent fallback.
    gh_assets.put(key, file, immutable=True)


def _get_receipt_body(key: str) -> bytes | None:
    return gh_assets.get_bytes(key)


def _missing_receipt(name: str, kind: str, err: Exception) -> MissingReceipt:
    """Convert a transport read failure to MissingReceipt, except when the
    archive transport is not configured at all (that ArchiveError is the
    clear configuration error callers must see)."""
    if isinstance(err, gh_assets.ArchiveError) and not os.environ.get("THOR_ARCHIVE_RELEASE"):
        raise err
    if isinstance(err, pages.PublicFetchError) and err.status != 404:
        raise err
    return MissingReceipt(f"Missing {kind} handoff: {name}")


def stage_channel_build(request: dict, name: str, root: Path, includes: list[str]) -> dict:
    channel_prefix(request)
    validate_commit_identity(request["commit"], name)
    selected = _select_files(root, includes)
    receipt = {"schema": 3, "request": request, "commit": request["commit"], "name": name,
               "files": _receipt_file_rows(selected)}
    if (signed := _signed_field(name, selected)) is not None:
        receipt["signed"] = signed
    validate_channel_receipt(receipt, request, name)
    return _stage(receipt, selected)


def read_channel_receipt(request: dict, name: str, *, public_base: str | None = None) -> dict:
    validate_commit_identity(request["commit"], name)
    key = channel_prefix(request) + receipt_name(name)
    try:
        if public_base is not None:
            receipt = pages.read_public_receipt(public_base, key)
        else:
            body = _get_receipt_body(key)
            if body is None:
                raise MissingReceipt(f"Missing channel handoff: {name}")
            receipt = json.loads(body)
    except (gh_assets.ArchiveError, pages.PublicFetchError) as err:
        raise _missing_receipt(name, "channel", err) from err
    validate_channel_receipt(receipt, request, name)
    return receipt


def fetch_channel_build(request: dict, names: list[str], root: Path,
                        includes: list[str] | None = None, *, public_base: str | None = None) -> list[dict]:
    receipts = [read_channel_receipt(request, name, public_base=public_base) for name in names]
    return _fetch_receipts(receipts, root, includes, public_base=public_base)


def _stage(receipt: dict, selected: dict[str, Path]) -> dict:
    """Publish completion only after every immutable artifact upload succeeds."""
    prefix = _prefix(receipt)
    for row in receipt["files"]:
        _put(prefix + row["path"], str(selected[row["path"]]), receipt.get("tag", ""))
    with tempfile.TemporaryDirectory() as directory:
        file = Path(directory) / receipt_name(receipt["name"])
        file.write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        _put(prefix + file.name, str(file), receipt.get("tag", ""))
    return receipt


def stage(tag: str, commit: str, name: str, root: Path, includes: list[str]) -> dict:
    validate_identity(tag, commit, name)
    selected = _select_files(root, includes)
    receipt = {"schema": 1, "tag": tag, "commit": commit, "name": name,
               "files": _receipt_file_rows(selected)}
    if (signed := _signed_field(name, selected)) is not None:
        receipt["signed"] = signed
    validate_receipt(receipt, tag, commit, name)
    return _stage(receipt, selected)


def stage_commit_build(commit: str, name: str, root: Path, includes: list[str]) -> dict:
    """Stage tagless artifacts. Identical retries pass; different bytes fail."""
    validate_commit_identity(commit, name)
    selected = _select_files(root, includes)
    receipt = {"schema": 2, "commit": commit, "name": name,
               "files": _receipt_file_rows(selected)}
    if (signed := _signed_field(name, selected)) is not None:
        receipt["signed"] = signed
    validate_commit_receipt(receipt, commit, name)
    return _stage(receipt, selected)


def read_receipt(tag: str, commit: str, name: str, *, public_base: str | None = None) -> dict:
    validate_identity(tag, commit, name)
    key = pages.staging_key_for(tag, receipt_name(name))
    if public_base is not None:
        receipt = pages.read_public_receipt(public_base, key)
    else:
        body = _get_receipt_body(key)
        if body is None:
            raise ValueError(f"Missing release handoff: {name}")
        receipt = json.loads(body)
    validate_receipt(receipt, tag, commit, name)
    return receipt


def read_commit_receipt(commit: str, name: str, *, public_base: str | None = None) -> dict:
    validate_commit_identity(commit, name)
    key = pages.commit_key_for(commit, receipt_name(name))
    try:
        if public_base is not None:
            receipt = pages.read_public_receipt(public_base, key)
        else:
            body = _get_receipt_body(key)
            if body is None:
                raise MissingReceipt(f"Missing commit handoff: {name}")
            receipt = json.loads(body)
    except (gh_assets.ArchiveError, pages.PublicFetchError) as err:
        raise _missing_receipt(name, "commit", err) from err
    validate_commit_receipt(receipt, commit, name)
    return receipt


def fetch(tag: str, commit: str, names: list[str], root: Path,
          includes: list[str] | None = None, *, public_base: str | None = None,
          require_files: bool = True) -> list[dict]:
    receipts = [read_receipt(tag, commit, name, public_base=public_base) for name in names]
    return _fetch_receipts(receipts, root, includes, public_base=public_base,
                           require_files=require_files)


def fetch_commit_build(commit: str, names: list[str], root: Path,
                       includes: list[str] | None = None, *, public_base: str | None = None) -> list[dict]:
    """Fetch commit artifacts through the shared receipt-bound transport."""
    receipts = [read_commit_receipt(commit, name, public_base=public_base) for name in names]
    return _fetch_receipts(receipts, root, includes, public_base=public_base)


def _fetch_receipts(receipts: list[dict], root: Path,
                    includes: list[str] | None = None, *, public_base: str | None = None,
                    require_files: bool = True) -> list[dict]:
    """Download exact receipt-bound bytes before writing local receipt copies."""
    root = root.resolve()
    selected = {}
    for receipt in receipts:
        prefix = _prefix(receipt)
        for row in receipt["files"]:
            if includes and not any(fnmatch.fnmatchcase(row["path"], pattern) for pattern in includes):
                continue
            item = row, prefix + row["path"]
            prior = selected.get(row["path"].casefold())
            if prior is not None and prior != item:
                raise ValueError("Conflicting release file receipts")
            target = root / PurePosixPath(row["path"])
            if not target.resolve().is_relative_to(root):
                raise ValueError("Release artifact path escapes its download root")
            selected[row["path"].casefold()] = item
    if not selected and require_files:
        raise ValueError("No files selected from release handoff")
    root.mkdir(parents=True, exist_ok=True)
    from scripts.releases.progress import log

    total = sum(row["size"] for row, _key in selected.values())
    log(f"Downloading {len(selected)} receipt-bound files ({total / 1e9:.1f} GB)")
    for number, (row, key) in enumerate(selected.values(), start=1):
        log(f"  [{number}/{len(selected)}] {key} ({row['size'] / 1e6:.0f} MB)")
        if public_base is None:
            # Without THOR_ARCHIVE_RELEASE, gh_assets raises ArchiveError
            # via release_tag() — a clear configuration error.
            gh_assets.download(key, root / row["path"],
                               expected_size=row["size"], expected_sha256=row["sha256"])
        else:
            pages.download_public_object(public_base, key, root / row["path"],
                                      expected_size=row["size"], expected_sha256=row["sha256"])
    for receipt in receipts:
        (root / receipt_name(receipt["name"])).write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return receipts


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["stage", "fetch"])
    parser.add_argument("--tag", default=os.environ.get("THOR_PAYLOAD_TAG") or os.environ.get("RELEASE_TAG"), required=False)
    parser.add_argument("--commit-build", default=os.environ.get("THOR_BUILD_COMMIT"),
                        help="Commit-only mode: stage/fetch under releases/commit/<sha>/ "
                             "with schema-2 receipts (no tag; exact full SHA required)")
    parser.add_argument("--channel-request", type=Path, help="Pinned admitted channel request JSON")
    parser.add_argument("--commit", default=None,
                        help="Artifact commit. Must equal --commit-build when both are supplied.")
    parser.add_argument("--name", action="append", required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--include", action="append")
    parser.add_argument("--public-base", help="Fetch from the public archive without archive credentials")
    args = parser.parse_args(argv)
    if args.public_base is not None and args.command != 'fetch':
        parser.error('--public-base is only supported for fetch')
    if args.channel_request:
        request = json.loads(args.channel_request.read_text(encoding="utf-8-sig"))
        # One-dispatch runs export THOR_PAYLOAD_TAG/THOR_BUILD_COMMIT to
        # every leg, and argparse defaults pick them up even when the leg's
        # explicit args name only --channel-request. A commit equal to the
        # request's own is provenance, not selection; only a genuinely
        # different commit (or any tag) is an override attempt.
        if args.tag or (args.commit_build and args.commit_build != request.get("commit")) \
                or (args.commit and args.commit != request.get("commit")):
            parser.error("Channel requests cannot select a tag or another commit")
        if args.command == "stage":
            if len(args.name) != 1 or not args.include:
                parser.error("stage needs one name and at least one include pattern")
            stage_channel_build(request, args.name[0], args.root, args.include)
        else:
            fetch_channel_build(request, args.name, args.root, args.include, public_base=args.public_base)
        return
    if args.commit_build:
        if args.tag:
            parser.error("--commit-build and --tag are mutually exclusive")
        if args.commit and args.commit != args.commit_build:
            parser.error("--commit must equal --commit-build (they name the same commit)")
        commit = args.commit_build
        if args.command == "stage":
            if len(args.name) != 1 or not args.include:
                parser.error("stage needs one name and at least one include pattern")
            stage_commit_build(commit, args.name[0], args.root, args.include)
        else:
            fetch_commit_build(commit, args.name, args.root, args.include, public_base=args.public_base)
        return
    if args.command == "stage":
        if len(args.name) != 1 or not args.include:
            parser.error("stage needs one name and at least one include pattern")
        stage(args.tag, args.commit, args.name[0], args.root, args.include)
    else:
        fetch(args.tag, args.commit, args.name, args.root, args.include, public_base=args.public_base)


if __name__ == "__main__":
    main()
