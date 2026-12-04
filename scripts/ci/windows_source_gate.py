"""Decide the Windows aggregate of the Install & Update E2E source matrix.

The source matrix gate (``.github/workflows/install-e2e.yml``, job
``source-gate``) used to require every OS aggregate to be ``success`` with
legs generated. A release cut ``--without windows`` ships no Windows
package — the Windows update channel stays on its previous release — yet
the gate still failed the release on its Windows legs: in rc.14 (run
47341056810) the cut was ``--without windows --without windows-store``
and the gate failed with ``WINDOWS source matrix result=failure
(legs=72)`` over install.ps1 legs that ran for ~2 h and timed out on the
runner (powershell/csc ETIMEDOUT), not on a product regression.

This module is the gate's Windows decision, tied to the claim's windows
lane (``scripts/releases/lanes.py``; the same flag that already gates the
win32 candidates, the win32 transitions and the signed-package
acceptance). The workflow passes it as ``--windows-lane`` and generates
no Windows legs when it is off, so in practice the aggregate arrives
``skipped`` with 0 legs; the decision forgives whatever the aggregate
reports when the lane is off, so a future edit that lets the legs run
again cannot re-block a Windows-less release either:

- lane on: ``pass`` exactly when the aggregate is ``success`` with legs
  generated — a Windows failure blocks exactly like Linux.
- lane off: ``forgiven`` — the release proceeds without tested Windows
  artifacts, and the warning says so. Windows is NOT tested in this
  release. (A ``success`` with legs generated still reports ``pass``:
  legs that ran and passed need no forgiveness.)
- a missing or unparsable lane flag fails closed: the CLI refuses it
  rather than guessing the release ships Windows or not.
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class Verdict:
    """The gate's answer for one Windows aggregate."""

    verdict: str  # "pass" | "forgiven" | "blocked"
    reason: str = ""


def decide(result: str, legs: int, windows_lane_on: bool) -> Verdict:
    """The Windows verdict for an aggregate ``result`` over ``legs`` legs."""
    if result == "success" and legs > 0:
        return Verdict("pass", "Windows legs passed")
    if not windows_lane_on:
        return Verdict(
            "forgiven",
            "windows lane off: the release ships no Windows package, so its "
            "install/update legs are out of scope; Windows is not tested in "
            "this release",
        )
    return Verdict("blocked", f"Windows source matrix result={result} (legs={legs})")


def _report(verdict: Verdict) -> list[str]:
    """Human lines plus workflow-command annotations for the verdict."""
    if verdict.verdict == "forgiven":
        return [f"::warning::WINDOWS source matrix forgiven: {verdict.reason}"]
    if verdict.verdict == "blocked":
        return [f"::error::WINDOWS source matrix: {verdict.reason}"]
    return ["WINDOWS source matrix: gate passed"]


def main(argv: list[str] | None = None) -> int:
    """Decide one aggregate; exit 0 when the gate may pass, else 1."""
    parser = argparse.ArgumentParser(
        description="Decide the Windows aggregate of the E2E source matrix.",
    )
    parser.add_argument(
        "--result", required=True,
        help="the Windows aggregate result (success, failure, skipped, "
             "cancelled, abandoned)",
    )
    parser.add_argument(
        "--legs", type=int, required=True,
        help="legs the matrix generated for Windows",
    )
    parser.add_argument(
        "--windows-lane", default="true",
        help="the claim's windows lane flag (true/false). The default is "
             "true: a missing flag never forgives, so a caller that forgets "
             "to pass the lane keeps the strict gate.",
    )
    args = parser.parse_args(argv)
    lane = args.windows_lane.strip().lower()
    if lane not in ("true", "false"):
        parser.error("--windows-lane must be true or false")
    verdict = decide(args.result, args.legs, lane == "true")
    for line in _report(verdict):
        print(line)
    return 0 if verdict.verdict in ("pass", "forgiven") else 1


if __name__ == "__main__":
    raise SystemExit(main())
