"""Merge per-slice test-duration caches into one complete cache.

Each ``Run tests`` shard saves its own duration file
(``test-durations-<run>-<slice>``), and ``actions/cache`` restore only
returns a single winner — so a shard's fresh durations never reliably
reach the next run (rc.17i section 2: shard 2 never won the restore race
in 6 runs, and its slow files fell back to the flat 600 s cap).

This script is the merge step of the ``merge-durations`` job in
``.github/workflows/tests.yml``: it reads every slice's
``test_durations.json`` (downloaded as artifacts into
``<artifacts-dir>/test-durations-*/``), unions them, and writes one
merged file. On conflict the larger value wins: each file is only
executed by one slice per run, so a fresh value exists in exactly one
input and the other inputs carry the stale value from the shared
restore winner — without per-entry provenance, max is the only safe
rule.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path


def load_durations_file(path: Path) -> dict[str, float]:
    """Read one slice's duration file, validating shape and values.

    Returns a mapping of repo-relative file path to wall-clock seconds.
    Raises ValueError (naming the file) on corrupt input.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ValueError(f"corrupt duration file {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"corrupt duration file {path}: top level is not an object")
    out: dict[str, float] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            raise ValueError(f"corrupt duration file {path}: non-string key {key!r}")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(
                f"corrupt duration file {path}: non-numeric value for {key!r}"
            )
        if value < 0:
            raise ValueError(f"corrupt duration file {path}: negative value for {key!r}")
        out[key] = float(value)
    return out


def merge_durations(artifacts_dir: Path) -> tuple[dict[str, float], list[tuple[str, int]]]:
    """Merge every ``*/test_durations.json`` under ``artifacts_dir``.

    Returns (merged, per_input) where per_input is a list of
    (input name, entry count) in sorted input order. Raises ValueError
    if any input is corrupt or the merge loses entries.
    """
    inputs = sorted(artifacts_dir.glob("*/test_durations.json"))
    merged: dict[str, float] = {}
    per_input: list[tuple[str, int]] = []
    for path in inputs:
        data = load_durations_file(path)
        per_input.append((path.parent.name, len(data)))
        for key, value in data.items():
            merged[key] = max(merged.get(key, value), value)
    if per_input and len(merged) < max(count for _, count in per_input):
        raise ValueError(
            f"merged {len(merged)} entries, fewer than the largest input "
            f"({max(count for _, count in per_input)}) — entries lost"
        )
    return merged, per_input


def write_atomic(path: Path, data: dict[str, float]) -> None:
    """Write ``data`` as JSON to ``path`` atomically (temp file + rename)."""
    text = json.dumps(data, indent=2, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        print("usage: merge_test_durations.py <artifacts-dir> <output-path>", file=sys.stderr)
        return 2
    artifacts_dir, output = Path(args[0]), Path(args[1])
    try:
        merged, per_input = merge_durations(artifacts_dir)
    except ValueError as exc:
        print(f"merge_test_durations: error: {exc}", file=sys.stderr)
        return 1
    if not per_input:
        print("merge_test_durations: no duration inputs found, nothing to merge")
        return 0
    try:
        write_atomic(output, merged)
    except OSError as exc:
        print(f"merge_test_durations: error: cannot write {output}: {exc}", file=sys.stderr)
        return 1
    counts = ", ".join(f"{name}={count}" for name, count in per_input)
    print(
        f"merge_test_durations: merged {len(merged)} entries "
        f"from {len(per_input)} inputs ({counts})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
