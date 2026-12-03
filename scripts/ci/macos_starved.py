"""Starved-vs-failed classification for the macOS release gates.

The shared macOS arm64 pool starved the macOS legs five releases running
(rc.7 0/35 legs served, rc.8 11/35, rc.10 0/12, rc.11 0/11, rc.12 0/12+),
so gates that only read an aggregate result kept refusing the release over
legs that never ran at all. GitHub reports such a job as ``abandoned`` in
``needs.*.result`` (the documented values are only ``success``/``failure``/
``cancelled``/``skipped``) while the jobs API shows it as ``cancelled`` —
so no aggregate, and no workflow-call result, can be trusted to tell
starvation apart from a real failure. Every gate below therefore classifies
from the run's own job list (``gh api .../actions/runs/<id>/jobs``), where
a job that never got a runner is visible as 0 steps with ``runner_id`` 0:

- a group is ``starved`` when none of its jobs ran a single step
  (``cancelled``/``skipped`` with 0 steps — it never got a runner, or it
  natively skipped because no driver is configured for it). Starved groups
  do NOT block the release; each one is annotated with a warning.
- a group is ``blocked`` when any of its jobs ran and did not pass: a
  ``failure`` conclusion, or a non-success conclusion after at least one
  step (cancelled/timed-out mid-run — it had a runner). Blocked groups
  still fail the gate, exactly like Linux and Windows.
- a group is ``pass`` when one of its jobs succeeded.

So a release CAN ship with no tested macOS artifacts when the pool
starves — that is the documented trade-off, and the warnings say so on
every such run. The classifier fails closed: when it cannot find the
groups it expects, or a group is inconclusive, it reports ``unknown`` and
the gate fails rather than silently passing.

The same rule lives in ``scripts/ci/macos_source_gate.py`` for the
Install & Update E2E source matrix; this module is the shared form the
downstream gates (bundle build/smoke, candidate manifest, acceptance,
CI aggregate) classify against. Keep the two in agreement.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass

# Conclusions a job can end with while still counting as "ran and passed"
# for its group. A skipped inner job (native capability skip, or a sibling
# of a leg that never started) never blocks either — it only matters when
# it is the whole group's story, and then the group is starved, not passed.
_PASSING_CONCLUSIONS = ("success", "skipped")

# The darwin candidate call as named in stable-release.yml. The candidate
# manifest and acceptance gate scope their "no failure in the call" guard
# to this prefix; a rename there must rename this too (classification then
# fails closed with "unknown" instead of silently passing).
DARWIN_CALL_PREFIX = "Build signed release candidates (darwin-arm64) / "
INSTALL_E2E_PREFIX = "Install and update E2E / macos: "
INSTALL_E2E_CALL_PREFIX = "Install and update E2E / "
PM_BUNDLE_PREFIX = "pm-bundle / "
SMOKE_CALL_SEGMENT = "Smoke macOS arm64 dmg/zip"
SMOKE_JOB = "macOS install and chat"
BUILD_RELEASE_SEGMENT = "bundled darwin-arm64 (darwin-arm64, macos-15)"
BUILD_COMMIT_PREFIX = "bundled darwin-arm64 (commit)"


@dataclass(frozen=True)
class Classification:
    """The verdict over a group (or a combination) of macOS jobs."""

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


def _last_segment(name: str) -> str:
    """The job name's last `` / `` segment (the name itself when unprefixed)."""
    return name.split(" / ")[-1]


def classify_entries(entries: list[dict], label: str = "jobs") -> Classification:
    """Classify one group of job entries: ("pass"|"starved"|"blocked"|"unknown", ...)."""
    if not entries:
        return Classification("unknown", 0, reason=f"{label}: no jobs found")
    failures = [e for e in entries if e.get("conclusion") == "failure"]
    if failures:
        return Classification("blocked", len(entries), blocked=(label,),
                              blocked_reasons=(f"{label}: {len(failures)} job(s) failed",))
    ran_and_did_not_pass = [
        e for e in entries
        if _step_count(e) > 0 and e.get("conclusion") not in _PASSING_CONCLUSIONS
    ]
    if ran_and_did_not_pass:
        details = ", ".join(
            sorted({f"{e.get('conclusion')} after {_step_count(e)} step(s)"
                    for e in ran_and_did_not_pass})
        )
        return Classification("blocked", len(entries), blocked=(label,),
                              blocked_reasons=(f"{label}: ran and did not pass ({details})",))
    if any(e.get("conclusion") == "success" for e in entries):
        return Classification("pass", len(entries), passed=(label,))
    # A job with no conclusion yet has not finished; fail closed rather than
    # mistaking a still-queued group for a starved one.
    if any(e.get("conclusion") is None for e in entries):
        return Classification("blocked", len(entries), blocked=(label,),
                              blocked_reasons=(f"{label}: a job has no conclusion yet",))
    if all(_step_count(e) == 0 for e in entries):
        return Classification("starved", len(entries), starved=(label,),
                              reason=f"{label}: never ran (0 steps)")
    return Classification("blocked", len(entries), blocked=(label,),
                          reason=f"{label}: inconclusive job states, failing closed")


def _combine(results: list[Classification], *, label: str = "jobs") -> Classification:
    """One verdict over several groups: blocked beats unknown beats starved beats pass."""
    found = sum(result.found for result in results)
    passed = tuple(name for result in results for name in result.passed)
    starved = tuple(name for result in results for name in result.starved)
    blocked = tuple(name for result in results for name in result.blocked)
    reasons = tuple(reason for result in results for reason in result.blocked_reasons)
    if not results:
        return Classification("unknown", 0, reason=f"{label}: no jobs found")
    if blocked:
        return Classification("blocked", found, passed=passed, starved=starved,
                              blocked=blocked, blocked_reasons=reasons,
                              reason=f"{len(blocked)} group(s) ran and did not pass")
    if any(result.verdict == "unknown" for result in results):
        return Classification("unknown", found, passed=passed, starved=starved,
                              reason=f"{label}: a group could not be classified")
    if starved:
        return Classification("starved", found, passed=passed, starved=starved,
                              reason=f"{len(starved)} of {len(results)} group(s) never ran "
                                     "(pool starvation); release proceeds without tested "
                                     "macOS artifacts")
    return Classification("pass", found, passed=passed, reason="all groups passed")


def darwin_build_entries(jobs: list[dict]) -> dict[str, list[dict]]:
    """The darwin build legs, split by trust branch (release vs commit).

    The flattened name carries the matrix values when the leg ran
    (``bundled darwin-arm64 (darwin-arm64, macos-15)``) and no suffix when
    it was skipped, so the commit leg is matched by prefix. The result job
    itself (``bundled darwin-arm64 result``) matches neither shape.
    """
    release = [e for e in jobs if _last_segment(str(e.get("name", ""))) == BUILD_RELEASE_SEGMENT]
    commit = [e for e in jobs
              if _last_segment(str(e.get("name", ""))).startswith(BUILD_COMMIT_PREFIX)]
    return {"release": release, "commit": commit}


def classify_build(jobs: list[dict], *, selected: str = "release") -> Classification:
    """Classify the selected darwin build leg.

    ``selected`` is the trust branch the run chose (``release`` for tag and
    candidate runs, ``commit`` for commit/channel builds). The other branch
    must not have run at all.
    """
    legs = darwin_build_entries(jobs)
    other = "commit" if selected == "release" else "release"
    if not legs[selected] or not legs[other]:
        return Classification("unknown", len(legs[selected]) + len(legs[other]),
                              reason="darwin build leg(s) not found in the run's job list")
    if any(e.get("conclusion") != "skipped" for e in legs[other]):
        return Classification(
            "blocked", len(legs[selected]) + len(legs[other]), blocked=("bundled darwin-arm64",),
            blocked_reasons=(f"bundled darwin-arm64: the other trust branch ({other}) ran",),
            reason="bundled darwin-arm64: the other trust branch ran")
    result = classify_entries(legs[selected], label="bundled darwin-arm64")
    return result


def darwin_smoke_entries(jobs: list[dict]) -> dict[str, list[dict]]:
    """The native macOS smoke legs, grouped by their smoke-call segment (one per format).

    Only the native ``macOS install and chat`` job decides a leg: the
    call's ubuntu ``validate`` job succeeds even when the macOS legs
    starve. The call segment carries the matrix format when the leg ran
    (``... (dmg)``) and no suffix when it was skipped, so it is matched by
    prefix; the call-level entry itself (``Smoke macOS arm64 dmg/zip``)
    has no native job and is ignored.
    """
    groups: dict[str, list[dict]] = {}
    for entry in jobs:
        segments = str(entry.get("name", "")).split(" / ")
        if not segments or segments[-1] != SMOKE_JOB:
            continue
        call = next((s for s in segments if s.startswith(SMOKE_CALL_SEGMENT)), None)
        if call is None:
            continue
        groups.setdefault(call, []).append(entry)
    return groups


def classify_smoke(jobs: list[dict]) -> Classification:
    """Classify the darwin smoke legs (one group per format)."""
    groups = darwin_smoke_entries(jobs)
    if not groups:
        return Classification("unknown", 0,
                              reason="no macOS smoke leg found in the run's job list")
    return _combine([classify_entries(entries, label=call)
                     for call, entries in sorted(groups.items())],
                    label="macOS smoke")


def classify_darwin_call(jobs: list[dict], *, selected: str = "release") -> Classification:
    """Classify the whole darwin candidate call for the stable-release consumers.

    Starved when the build starved (then no smoke could run) or when the
    build passed but the smoke starved. Blocked when any job in the call
    failed — a failed result/phase job behind a starved build is a real
    gate failure, not starvation — and unknown when the build passed but
    the smoke has no verdict at all.
    """
    call = [e for e in jobs if str(e.get("name", "")).startswith(DARWIN_CALL_PREFIX)]
    if not call:
        return Classification("unknown", 0,
                              reason="no darwin candidate call found in the run's job list")
    failures = [e for e in call if e.get("conclusion") == "failure"]
    if failures:
        return Classification("blocked", len(call), blocked=("darwin-arm64",),
                              blocked_reasons=(f"darwin candidate call: {len(failures)} job(s) failed",))
    build = classify_build(jobs, selected=selected)
    if build.verdict in ("blocked", "unknown"):
        return build
    smoke = classify_smoke(jobs)
    if build.verdict == "starved":
        if smoke.verdict in ("blocked", "pass"):
            return Classification("blocked", build.found + smoke.found,
                                  blocked=("darwin-arm64",),
                                  blocked_reasons=("darwin build starved but its smoke "
                                                   f"{smoke.verdict}",))
        return Classification("starved", build.found + smoke.found, starved=build.starved,
                              reason="darwin build starved; release proceeds without "
                                     "a tested macOS artifact")
    if smoke.verdict == "starved":
        return Classification("starved", build.found + smoke.found, starved=smoke.starved,
                              reason="darwin smoke starved; release proceeds without "
                                     "a tested macOS artifact")
    if smoke.verdict == "pass":
        return Classification("pass", build.found + smoke.found, passed=build.passed,
                              reason="darwin build and smoke passed")
    return Classification("unknown", build.found + smoke.found,
                          reason="darwin build passed but its smoke has no verdict")


def _install_e2e_legs(jobs: list[dict]) -> dict[str, list[dict]]:
    """The Install & Update E2E macOS source legs, grouped by leg name."""
    by_leg: dict[str, list[dict]] = {}
    for entry in jobs:
        name = str(entry.get("name", ""))
        if not name.startswith(INSTALL_E2E_PREFIX):
            continue
        leg = name[len(INSTALL_E2E_PREFIX):].split(" / ")[0]
        by_leg.setdefault(leg, []).append(entry)
    return by_leg


def classify_install_e2e(jobs: list[dict]) -> Classification:
    """Classify the Install & Update E2E call's macOS legs for the acceptance gate.

    The source gate itself is the authority on the matrix (it knows how
    many legs the matrix generated, which the acceptance gate cannot see),
    so a starved verdict also requires that gate to have passed; any
    failure anywhere in the call blocks, and all-passed legs with a
    non-success call is unknown (something else was cancelled).
    """
    call = [e for e in jobs if str(e.get("name", "")).startswith(INSTALL_E2E_CALL_PREFIX)]
    if not call:
        return Classification("unknown", 0,
                              reason="no install-E2E call found in the run's job list")
    if any(e.get("conclusion") == "failure" for e in call):
        return Classification("blocked", len(call), blocked=("install-e2e",),
                              blocked_reasons=("install-E2E call: a job failed",))
    gate = [e for e in call if _last_segment(str(e.get("name", ""))) == "Source matrix gate"]
    if not gate or any(e.get("conclusion") != "success" for e in gate):
        return Classification("blocked", len(call), blocked=("install-e2e",),
                              blocked_reasons=("install-E2E source gate did not pass",))
    legs = _install_e2e_legs(jobs)
    if not legs:
        return Classification("unknown", len(call),
                              reason="no macOS source legs found in the run's job list")
    combined = _combine([classify_entries(entries, label=leg)
                         for leg, entries in sorted(legs.items())],
                        label="macOS source matrix")
    if combined.verdict == "pass":
        return Classification("unknown", combined.found,
                              reason="install-E2E macOS legs passed but the call did not succeed")
    return combined


def classify_pm_bundle(jobs: list[dict]) -> Classification:
    """Classify the pm-bundle call: starved only when the darwin leg never ran and Windows passed."""
    call = [e for e in jobs if str(e.get("name", "")).startswith(PM_BUNDLE_PREFIX)]
    if not call:
        return Classification("unknown", 0,
                              reason="no pm-bundle call found in the run's job list")
    if any(e.get("conclusion") == "failure" for e in call):
        return Classification("blocked", len(call), blocked=("pm-bundle",),
                              blocked_reasons=("pm-bundle call: a job failed",))
    darwin = [e for e in call if _last_segment(str(e.get("name", ""))) == "bundle darwin-arm64"]
    win32 = [e for e in call
             if _last_segment(str(e.get("name", ""))) in ("bundle win32-x64", "bundle win32-arm64")]
    if not darwin or not win32:
        return Classification("unknown", len(call),
                              reason="pm-bundle legs not found in the run's job list")
    if not all(e.get("conclusion") == "success" for e in win32):
        return Classification("blocked", len(call), blocked=("pm-bundle",),
                              blocked_reasons=("pm-bundle Windows legs did not all pass",))
    result = classify_entries(darwin, label="bundle darwin-arm64")
    if result.verdict == "pass":
        return Classification("unknown", result.found,
                              reason="pm-bundle darwin leg passed but the call did not succeed")
    return result


def classify_tests_os(jobs: list[dict]) -> Classification:
    """Classify the tests-os legs: starved only when the macOS legs never ran and Windows passed."""
    macos = [e for e in jobs if _last_segment(str(e.get("name", ""))).startswith("macOS-only tests")]
    windows = [e for e in jobs
               if _last_segment(str(e.get("name", ""))).startswith("Windows-only tests")]
    if not macos or not windows:
        return Classification("unknown", len(macos) + len(windows),
                              reason="tests-os legs not found in the run's job list")
    if any(e.get("conclusion") == "failure" for e in macos + windows):
        return Classification("blocked", len(macos) + len(windows), blocked=("tests-os",),
                              blocked_reasons=("tests-os: a leg failed",))
    if not all(e.get("conclusion") == "success" for e in windows):
        return Classification("blocked", len(macos) + len(windows), blocked=("tests-os",),
                              blocked_reasons=("tests-os Windows legs did not all pass",))
    by_leg: dict[str, list[dict]] = {}
    for entry in macos:
        by_leg.setdefault(_last_segment(str(entry.get("name", ""))), []).append(entry)
    return _combine([classify_entries(entries, label=leg)
                     for leg, entries in sorted(by_leg.items())],
                    label="macOS-only tests")


def fetch_run_jobs(repo: str, run_id: int | str) -> list[dict]:
    """The run's job list via ``gh api`` (paginated, NDJSON-shaped rows).

    Raises RuntimeError when the API call fails: callers fail closed on
    that, so a classification failure blocks the release instead of
    silently passing it.
    """
    if not repo or not str(run_id):
        raise RuntimeError("gh api jobs list failed: missing GITHUB_REPOSITORY or GITHUB_RUN_ID")
    try:
        result = subprocess.run(
            ["gh", "api", f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100",
             "--paginate", "--jq", ".jobs[] | {name, conclusion, steps: (.steps // [] | length)}"],
            capture_output=True, text=True, encoding="utf-8", check=False, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"gh api jobs list failed: {error}") from error
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"gh api jobs list failed: {detail}")
    return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]


def _read_jobs(path: str) -> list[dict]:
    """Read jobs NDJSON from a file, or stdin when path is "-"."""
    text = sys.stdin.read() if path == "-" else open(path, encoding="utf-8-sig").read()
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _report(subject: str, result: Classification) -> list[str]:
    """Human lines plus workflow-command annotations for the verdict."""
    lines = [
        f"{subject}: {result.found} group(s) classified "
        f"(passed={len(result.passed)} starved={len(result.starved)} "
        f"blocked={len(result.blocked)})",
    ]
    for label in result.starved:
        lines.append(
            f"::warning::{subject} '{label}' never ran (0 steps, pool starvation) — "
            "not blocking the release; no tested macOS artifact for this leg"
        )
    for reason in result.blocked_reasons:
        lines.append(f"::error::{subject} {reason}")
    if result.verdict == "starved":
        lines.append(
            f"::warning::{subject} starved: the release proceeds "
            "without tested macOS artifacts"
        )
    if result.verdict in ("blocked", "unknown"):
        lines.append(f"::error::{subject}: {result.reason}")
    lines.append(f"verdict={result.verdict}")
    return lines


def _write_output(name: str | None, value: str) -> None:
    """Write ``name=value`` to $GITHUB_OUTPUT, when on a runner and asked."""
    output_path = os.environ.get("GITHUB_OUTPUT")
    if not output_path or not name:
        return
    with open(output_path, "a", encoding="utf-8") as handle:
        handle.write(f"{name}={value}\n")


_MODES = {
    "build": ("macOS darwin build", lambda jobs, args: classify_build(jobs, selected=args.selected)),
    "smoke": ("macOS darwin smoke", lambda jobs, args: classify_smoke(jobs)),
    "tests-os": ("macOS tests-os legs", lambda jobs, args: classify_tests_os(jobs)),
}


def main(argv: list[str] | None = None) -> int:
    """Classify a jobs listing; exit 0 when the gate may pass, else 1 (2 on unreadable input)."""
    parser = argparse.ArgumentParser(
        description="Classify macOS jobs as passed, starved or blocked.",
    )
    parser.add_argument("--mode", choices=tuple(_MODES), required=True)
    parser.add_argument(
        "--jobs", default="-",
        help="NDJSON jobs listing (gh api .../jobs --paginate --jq "
             "'{name, conclusion, steps: (.steps // [] | length)}'); "
             "'-' reads stdin",
    )
    parser.add_argument("--selected", choices=("release", "commit"), default="release",
                        help="trust branch the darwin build chose (build mode only)")
    parser.add_argument("--output-name", default=None,
                        help="GITHUB_OUTPUT name to write the verdict to")
    parser.add_argument("--output-value", choices=("verdict", "starved"), default="verdict",
                        help="'verdict' writes the verdict; 'starved' writes "
                             "true only when the verdict is starved")
    args = parser.parse_args(argv)
    try:
        jobs = _read_jobs(args.jobs)
    except (OSError, ValueError) as exc:
        print(f"::error::cannot read jobs listing: {exc}")
        return 2
    subject, classify = _MODES[args.mode]
    result = classify(jobs, args)
    if args.mode == "build" and result.verdict == "pass":
        # The build-result job only runs this classifier when the selected
        # build did NOT succeed, so a passing leg here means the
        # trust-branch check failed another way: still blocked.
        print("::error::macOS darwin build: selected leg passed but the "
              "trust-branch check failed")
        print("::error::selected native build did not succeed, or the other trust branch was not skipped")
        return 1
    for line in _report(subject, result):
        print(line)
    if args.mode == "build" and result.verdict in ("blocked", "unknown"):
        print("::error::selected native build did not succeed, or the other trust branch was not skipped")
    for line in _report(subject, result):
        print(line)
    if args.output_value == "starved":
        value = "true" if result.verdict == "starved" else "false"
    else:
        value = result.verdict
    _write_output(args.output_name, value)
    return 0 if result.verdict in ("pass", "starved") else 1


if __name__ == "__main__":
    raise SystemExit(main())
