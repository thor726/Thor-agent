#!/usr/bin/env python3
"""Publish a flat Termux APT repository as GitHub Release assets.

The .deb is ~192 MB, far over the 100 MB per-file limit of the git repo
behind GitHub Pages, so the APT channel cannot live in that repo. Instead
each channel is one prerelease on this repository -- tag ``apt-stable`` or
``apt-canary`` -- holding the flat repo side by side: the .deb, Packages,
Packages.gz, Release, InRelease, Release.gpg and key.asc. Users point apt
at ``https://github.com/<repo>/releases/download/apt-<channel>/ ./``;
GitHub redirects asset downloads to its CDN and apt follows the redirect.

Upload order is the safety contract: package files first, indexes last
(InRelease very last), so a published index never references a file that
is not there yet. Stale .deb assets from the previous version are deleted
only after the new indexes are live and read back byte-identical.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

CHANNELS = ("stable", "canary")
# Indexes and key, in upload order; InRelease is the pointer apt reads
# first, so it goes last. Only files that exist are uploaded (an unsigned
# stage has no InRelease/Release.gpg/key.asc).
INDEX_ORDER = ("key.asc", "Packages.gz", "Packages", "Release.gpg",
               "Release", "InRelease")
REQUIRED = ("Packages", "Packages.gz", "Release")


def release_tag(channel: str) -> str:
    if channel not in CHANNELS:
        raise ValueError(f"unknown APT channel {channel!r}")
    return f"apt-{channel}"


def public_base(repo: str, channel: str) -> str:
    return f"https://github.com/{repo}/releases/download/{release_tag(channel)}"


def _run(runner, cmd: list[str], *, check: bool = True):
    result = runner(cmd, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise RuntimeError(
            f"{' '.join(cmd[:4])} failed: {(result.stderr or result.stdout).strip()}"
        )
    return result


def _ensure_release(runner, repo: str, channel: str) -> None:
    tag = release_tag(channel)
    view = _run(runner, ["gh", "release", "view", tag, "--repo", repo],
                check=False)
    if view.returncode == 0:
        return
    # Prerelease so the channel release never becomes the repo's Latest.
    _run(runner, [
        "gh", "release", "create", tag, "--repo", repo, "--prerelease",
        "--title", f"Thor Agent Termux APT ({channel})",
        "--notes",
        "Flat APT repository for Thor Agent on Termux. "
        "See the Android / Termux install docs; do not download these "
        "assets by hand.",
    ])


def _asset_digests(runner, repo: str, channel: str) -> dict[str, str]:
    """Existing asset name -> sha256 hex (empty when the digest is unknown)."""
    result = _run(runner, [
        "gh", "release", "view", release_tag(channel), "--repo", repo,
        "--json", "assets", "--jq",
        '.assets[] | [.name, (.digest // "")] | @tsv',
    ])
    digests = {}
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        name, _, digest = line.partition("\t")
        digests[name.strip()] = digest.strip().removeprefix("sha256:")
    return digests


def _verify_readback(opener, base: str, files: list[Path]) -> None:
    """Every uploaded index/key must read back byte-identical from the
    public URL before stale packages are deleted."""
    for path in files:
        expected = hashlib.sha256(path.read_bytes()).hexdigest()
        url = f"{base}/{path.name}"
        last = None
        for attempt in range(10):
            try:
                digest = hashlib.sha256()
                with opener(url, timeout=60) as response:
                    while chunk := response.read(1024 * 1024):
                        digest.update(chunk)
                if digest.hexdigest() == expected:
                    break
                last = "digest differs"
            except Exception as exc:  # CDN propagation lag after upload
                last = str(exc)
            time.sleep(3)
        else:
            raise RuntimeError(f"APT read-back failed for {url}: {last}")


def publish_flat_apt(
    apt_dir: Path,
    channel: str,
    *,
    repo: str | None = None,
    deb_only: bool = False,
    runner=subprocess.run,
    opener=urllib.request.urlopen,
) -> str:
    """Upload the flat repo in ``apt_dir`` to the channel release.

    ``deb_only`` uploads just the package files (stable candidate publish:
    bytes in place before acceptance, indexes still point at the previous
    version until promote). Returns the public base URL.
    """
    repo = repo or os.environ.get("GITHUB_REPOSITORY") or "thor726/Thor-agent"
    tag = release_tag(channel)
    debs = sorted(apt_dir.glob("*.deb"))
    if not debs:
        raise ValueError(f"no .deb files in flat APT dir {apt_dir}")
    indexes = [apt_dir / name for name in INDEX_ORDER if (apt_dir / name).is_file()]
    if not deb_only:
        missing = [name for name in REQUIRED if not (apt_dir / name).is_file()]
        if missing:
            raise ValueError(f"flat APT dir {apt_dir} is missing {missing}")
        if (apt_dir / "InRelease").is_file() and not (apt_dir / "key.asc").is_file():
            raise ValueError("signed flat APT repo without key.asc")

    _ensure_release(runner, repo, channel)
    previous = _asset_digests(runner, repo, channel)
    for path in debs + ([] if deb_only else indexes):
        # A rerun whose bytes already sit on the channel uploads nothing:
        # the live APT repo is never clobbered just to say the same thing.
        asset = path.name.replace("~", ".")
        if previous.get(asset) == hashlib.sha256(path.read_bytes()).hexdigest():
            continue
        _run(runner, ["gh", "release", "upload", tag, str(path),
                      "--clobber", "--repo", repo])
    base = public_base(repo, channel)
    if deb_only:
        return base
    _verify_readback(opener, base, indexes)
    # GitHub sanitizes '~' in asset names to '.'; never delete the
    # just-uploaded package under its sanitized name.
    keep = {path.name.replace("~", ".") for path in debs}
    for name in previous:
        if name.endswith(".deb") and name not in keep:
            _run(runner, ["gh", "release", "delete-asset", tag, name,
                          "--yes", "--repo", repo])
    return base


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", required=True, type=Path)
    parser.add_argument("--channel", required=True, choices=CHANNELS)
    parser.add_argument("--repo", default=None)
    parser.add_argument("--deb-only", action="store_true")
    args = parser.parse_args(argv)
    base = publish_flat_apt(args.dir, args.channel, repo=args.repo,
                            deb_only=args.deb_only)
    print(f"APT_{args.channel.upper()}_PUBLISHED {base}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
