"""Classify the macOS legs of the Install & Update E2E source matrix.

The source matrix gate (``.github/workflows/install-e2e.yml``, job
``source-gate``) used to require every OS aggregate to be ``success``. The
shared macOS arm64 pool starved the macOS matrix five releases running
(rc.7 0/35 legs served, rc.8 11/35, rc.10 0/12, rc.11 0/11, rc.12 0/12+),
so the gate kept refusing the release over legs that never ran at all:
in rc.12 (run 47161995973) all 8 runnable script legs were ``cancelled``
with 0 steps and the 4 desktop legs ``skipped`` with 0 steps, and the
gate failed with ``MACOS source matrix result=abandoned (legs=12)``.

This module tells pool starvation apart from a real failure, per leg,
from the run's own job list (``gh api .../actions/runs/<id>/jobs``):

- a leg is ``starved`` when none of its jobs ran a single step
  (``cancelled``/``skipped`` with 0 steps — it never got a runner, or it
  natively skipped because no driver is configured for it). Starved legs
  do NOT block the release; each one is annotated with a warning.
- a leg is ``blocked`` when any of its jobs ran and did not pass: a
  ``failure`` conclusion, or a non-success conclusion after at least one
  step (cancelled/timed-out mid-run — it had a runner). Blocked legs
  still fail the gate, exactly like Linux and Windows.
- a leg is ``passed`` when one of its jobs succeeded.

So a release CAN ship with no tested macOS artifacts when the pool
starves — that is the documented trade-off, and the warnings plus the
step summary say so on every such run. The classifier fails closed:
when it cannot find the legs it expects (no macOS entries at all, or a
different count than the matrix generated), it reports ``unknown`` and
the gate fails rather than silently passing.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass

WORKFLOW_NAME = "Install and update E2E"

# Conclusions a job can end with while still counting as "ran and passed"
# for its leg. A skipped inner job (native capability skip, or a sibling
# of a leg that never started) never blocks either — it only matters when
# it is the whole leg's story, and then the leg is starved, not passed.
_PASSING_CONCLUSIONS = ("success", "skipped")


@dataclass(frozen=True)
class Classification:
    """The verdict over one run's macOS source legs."""

    verdict: str  # "pass" | "starved" | "blocked" | "unknown"
    found: int
    passed: tuple[str, ...] = ()
    starved: tuple[str, ...] = ()
    blocked: tuple[str, ...] = ()
    blocked_reasons: tuple[str, ...] = ()
    reason: str = ""


def _step_count(entry: dict) -> int:
    """How many steps a jobs-API entry ran (list shape or counted shape)."""
    steps = entry.get("steps", [])
    if isinstance(steps, list):
        return len(steps)
    if isinstance(steps, int):
        return steps
    return 0


def _leg_of(name: str, prefix: str) -> str | None:
    """The matrix leg a job entry belongs to, or None when it is not one.

    A macOS source leg expands to several jobs named
    ``"<workflow> / macos: <leg> / <inner job>"``; the leg is the segment
    between the ``macos: `` prefix and the next `` / ``. Leg names never
    contain `` / `` (they are ``"<install> -> <update> (<ref> -> <ref>)"``).
    """
    if not name.startswith(prefix):
        return None
    rest = name[len(prefix):]
    leg, _, _ = rest.partition(" / ")
    return leg or None


def _classify_leg(leg: str, entries: list[dict]) -> tuple[str, str]:
    """Classify one leg: ("passed"|"starved"|"blocked", reason)."""
    failures = [e for e in entries if e.get("conclusion") == "failure"]
    if failures:
        return "blocked", f"{leg}: {len(failures)} job(s) failed"
    ran_and_did_not_pass = [
        e for e in entries
        if _step_count(e) > 0 and e.get("conclusion") not in _PASSING_CONCLUSIONS
    ]
    if ran_and_did_not_pass:
        details = ", ".join(
            sorted({f"{e.get('conclusion')} after {_step_count(e)} step(s)"
                    for e in ran_and_did_not_pass})
        )
        return "blocked", f"{leg}: ran and did not pass ({details})"
    if any(e.get("conclusion") == "success" for e in entries):
        return "passed", ""
    # A job with no conclusion yet has not finished; the gate only runs
    # after the matrix job concluded, so this is unexpected — fail closed
    # rather than mistaking a still-queued leg for a starved one.
    if any(e.get("conclusion") is None for e in entries):
        return "blocked", f"{leg}: a job has no conclusion yet"
    if all(_step_count(e) == 0 for e in entries):
        return "starved", f"{leg}: never ran (0 steps)"
    return "blocked", f"{leg}: inconclusive job states, failing closed"


def classify(
    jobs: list[dict],
    expected_legs: int,
    workflow_name: str = WORKFLOW_NAME,
) -> Classification:
    """Classify every macOS source leg found in a jobs-API listing."""
    prefix = f"{workflow_name} / macos: "
    by_leg: dict[str, list[dict]] = {}
    for entry in jobs:
        leg = _leg_of(str(entry.get("name", "")), prefix)
        if leg is not None:
            by_leg.setdefault(leg, []).append(entry)
    if not by_leg:
        return Classification(
            verdict="unknown", found=0,
            reason="no macOS source legs found in the run's job list",
        )
    if len(by_leg) != expected_legs:
        return Classification(
            verdict="unknown", found=len(by_leg),
            reason=(f"found {len(by_leg)} macOS source legs, "
                    f"matrix generated {expected_legs} — refusing to guess"),
        )
    passed: list[str] = []
    starved: list[str] = []
    blocked: list[str] = []
    blocked_reasons: list[str] = []
    for leg in sorted(by_leg):
        verdict, reason = _classify_leg(leg, by_leg[leg])
        if verdict == "passed":
            passed.append(leg)
        elif verdict == "starved":
            starved.append(leg)
        else:
            blocked.append(leg)
            blocked_reasons.append(reason)
    if blocked:
        return Classification(
            verdict="blocked", found=len(by_leg),
            passed=tuple(passed), starved=tuple(starved),
            blocked=tuple(blocked), blocked_reasons=tuple(blocked_reasons),
            reason=f"{len(blocked)} macOS leg(s) ran and did not pass",
        )
    if starved:
        return Classification(
            verdict="starved", found=len(by_leg),
            passed=tuple(passed), starved=tuple(starved),
            reason=(f"{len(starved)} of {len(by_leg)} macOS leg(s) never ran "
                    "(pool starvation); release proceeds without tested "
                    "macOS artifacts"),
        )
    return Classification(
        verdict="pass", found=len(by_leg), passed=tuple(passed),
        reason="all macOS legs passed",
    )


def _read_jobs(path: str) -> list[dict]:
    """Read jobs NDJSON from a file, or stdin when path is "-"."""
    text = sys.stdin.read() if path == "-" else open(path, encoding="utf-8-sig").read()
    jobs = []
    for line in text.splitlines():
        if line.strip():
            jobs.append(json.loads(line))
    return jobs


def _report(result: Classification) -> list[str]:
    """Human lines plus workflow-command annotations for the verdict."""
    lines = [
        f"macOS source matrix: {result.found} leg(s) classified "
        f"(passed={len(result.passed)} starved={len(result.starved)} "
        f"blocked={len(result.blocked)})",
    ]
    for leg in result.starved:
        lines.append(
            "::warning::macOS source leg "
            f"'{leg}' never ran (0 steps, pool starvation or native skip) — "
            "not blocking the release; no tested macOS artifact for this leg"
        )
    for reason in result.blocked_reasons:
        lines.append(f"::error::macOS source leg {reason}")
    if result.verdict == "starved":
        lines.append(
            "::warning::macOS source matrix starved: the release proceeds "
            "without tested macOS artifacts"
        )
    if result.verdict in ("blocked", "unknown"):
        lines.append(f"::error::macOS source matrix: {result.reason}")
    lines.append(f"verdict={result.verdict}")
    return lines


def _write_summary(result: Classification) -> None:
    """Note the starved-only pass on the step summary, when on a runner."""
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path or result.verdict != "starved":
        return
    with open(summary_path, "a", encoding="utf-8") as handle:
        handle.write(
            "\n### macOS source matrix: starved, release not blocked\n\n"
            "No macOS leg got a runner (0 steps each), so the source gate "
            "passed without tested macOS artifacts. Legs:\n\n"
            + "".join(f"- {leg}\n" for leg in result.starved)
        )


def main(argv: list[str] | None = None) -> int:
    """Classify a jobs listing; exit 0 when the gate may pass, else 1."""
    parser = argparse.ArgumentParser(
        description="Classify macOS source legs as passed, starved or blocked.",
    )
    parser.add_argument(
        "--jobs", default="-",
        help="NDJSON jobs listing (gh api .../jobs --jq "
             "'{name, conclusion, steps: (.steps // [] | length)}'); "
             "'-' reads stdin",
    )
    parser.add_argument(
        "--legs", type=int, required=True,
        help="legs the matrix generated (the gate's legs count)",
    )
    parser.add_argument(
        "--workflow-name", default=WORKFLOW_NAME,
        help="workflow display name prefixing the leg jobs",
    )
    args = parser.parse_args(argv)
    result = classify(
        _read_jobs(args.jobs), args.legs, workflow_name=args.workflow_name,
    )
    for line in _report(result):
        print(line)
    _write_summary(result)
    return 0 if result.verdict in ("pass", "starved") else 1


if __name__ == "__main__":
    raise SystemExit(main())
