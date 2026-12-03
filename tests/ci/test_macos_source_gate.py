"""macOS source-gate classification: pool starvation must not block a release.

Regression for rc.12 (run 47161995973): the shared macOS arm64 pool served
0 of 12 macOS source legs — the 8 runnable script legs were ``cancelled``
with 0 steps and the 4 desktop legs ``skipped`` with 0 steps — and the
source gate refused the release over them. The classifier under test must
call that shape ``starved`` (gate passes, warnings emitted) while a leg
that ran and failed still blocks.
"""
from __future__ import annotations

import json
from pathlib import Path

from scripts.ci.macos_source_gate import classify, main

WORKFLOW = "Install and update E2E"

SCRIPT_LEGS = [
    f"{install} -> {update} ({ref})"
    for install in ("installer-script", "installer-script+desktop")
    for update in ("thor-update", "thor-desktop-app-update")
    for ref in ("v0.23.5 -> HEAD", "HEAD -> NEXT")
]
DESKTOP_LEGS = [
    f"desktop-installer@latest -> {update} ({ref})"
    for update in ("thor-update", "thor-desktop-app-update")
    for ref in ("v0.23.5 -> HEAD", "HEAD -> NEXT")
]


def _entry(leg: str, inner: str, conclusion: str | None, steps: int | list = 0) -> dict:
    return {
        "name": f"{WORKFLOW} / macos: {leg} / {inner}",
        "conclusion": conclusion,
        "steps": steps,
    }


def _rc12_jobs() -> list[dict]:
    """The rc.12 macOS shape: 12 legs, 36 entries, no step ran anywhere."""
    jobs = []
    for leg in SCRIPT_LEGS:
        jobs.append(_entry(leg, "install & update / install & update", "cancelled", 0))
        jobs.append(_entry(leg, "Thor-Setup.dmg", "skipped", 0))
        jobs.append(_entry(leg, "packaged bundle (open-app-update)", "skipped", 0))
    for leg in DESKTOP_LEGS:
        # No driver is configured for the desktop arm on a source run, so
        # every inner job natively skips without requesting a runner.
        jobs.append(_entry(leg, "install & update", "skipped", 0))
        jobs.append(_entry(leg, "Thor-Setup.dmg", "skipped", 0))
        jobs.append(_entry(leg, "packaged bundle (open-app-update)", "skipped", 0))
    return jobs


def _jobs_file(tmp_path: Path, jobs: list[dict]) -> str:
    path = tmp_path / "jobs.ndjson"
    path.write_text(
        "".join(json.dumps(job) + "\n" for job in jobs), encoding="utf-8"
    )
    return str(path)


def test_rc12_shape_is_starved_not_blocked():
    result = classify(_rc12_jobs(), expected_legs=12)
    assert result.verdict == "starved"
    assert result.found == 12
    assert len(result.starved) == 12
    assert result.blocked == ()
    assert result.passed == ()


def test_a_single_passing_leg_is_a_pass():
    jobs = [
        _entry(SCRIPT_LEGS[0], "install & update / install & update",
               "success", 4),
    ]
    result = classify(jobs, expected_legs=1)
    assert result.verdict == "pass"
    assert result.passed == (SCRIPT_LEGS[0],)


def test_passed_legs_with_natively_skipped_siblings_pass_with_warnings():
    # The 8 script legs pass; the 4 desktop legs natively skip (no dmg is
    # configured on a source run), so the verdict is starved, not pass —
    # but nothing blocks.
    jobs = [
        _entry(leg, "install & update / install & update", "success", 4)
        for leg in SCRIPT_LEGS
    ]
    jobs += [
        _entry(leg, "install & update", "skipped", 0)
        for leg in DESKTOP_LEGS
    ]
    result = classify(jobs, expected_legs=12)
    assert result.verdict == "starved"
    assert len(result.passed) == 8
    assert len(result.starved) == 4
    assert result.blocked == ()


def test_a_leg_that_ran_and_failed_blocks():
    jobs = _rc12_jobs()
    jobs.append(_entry(SCRIPT_LEGS[0], "install & update / install & update",
                       "failure", 5))
    # The starved entry for the same leg stays: a leg blocks on any failure.
    result = classify(jobs, expected_legs=12)
    assert result.verdict == "blocked"
    assert result.blocked == (SCRIPT_LEGS[0],)
    assert len(result.starved) == 11


def test_a_leg_cancelled_after_starting_blocks():
    jobs = _rc12_jobs()
    jobs[0] = _entry(SCRIPT_LEGS[0], "install & update / install & update",
                     "cancelled", 3)
    result = classify(jobs, expected_legs=12)
    assert result.verdict == "blocked"
    assert result.blocked == (SCRIPT_LEGS[0],)


def test_one_failed_leg_blocks_even_when_the_rest_starved():
    jobs = [
        _entry(leg, "install & update / install & update", "cancelled", 0)
        for leg in SCRIPT_LEGS
    ]
    jobs[0] = _entry(SCRIPT_LEGS[0], "install & update / install & update",
                     "failure", 2)
    result = classify(jobs, expected_legs=8)
    assert result.verdict == "blocked"
    assert result.blocked == (SCRIPT_LEGS[0],)
    assert len(result.starved) == 7


def test_a_leg_with_a_success_beats_its_starved_siblings():
    jobs = [
        _entry(SCRIPT_LEGS[0], "install & update / install & update",
               "success", 4),
        _entry(SCRIPT_LEGS[0], "Thor-Setup.dmg", "skipped", 0),
        _entry(SCRIPT_LEGS[0], "packaged bundle (open-app-update)",
               "cancelled", 0),
    ]
    result = classify(jobs, expected_legs=1)
    assert result.verdict == "pass"
    assert result.passed == (SCRIPT_LEGS[0],)


def test_no_macos_entries_is_unknown_not_a_pass():
    jobs = [{"name": "Install and update E2E / linux: something",
             "conclusion": "success", "steps": 3}]
    result = classify(jobs, expected_legs=12)
    assert result.verdict == "unknown"
    assert result.found == 0


def test_leg_count_mismatch_is_unknown_not_a_pass():
    result = classify(_rc12_jobs(), expected_legs=11)
    assert result.verdict == "unknown"
    assert result.found == 12


def test_a_job_without_a_conclusion_fails_closed():
    jobs = _rc12_jobs()
    jobs[0] = _entry(SCRIPT_LEGS[0], "install & update / install & update",
                     None, 0)
    result = classify(jobs, expected_legs=12)
    assert result.verdict == "blocked"
    assert result.blocked == (SCRIPT_LEGS[0],)


def test_raw_api_step_lists_count_the_same():
    # The jobs API returns steps as a list; the gate's --jq counts them.
    # Either shape must classify identically.
    jobs = [
        _entry(SCRIPT_LEGS[0], "install & update / install & update",
               "failure", [{"name": "run", "conclusion": "failure"}]),
    ]
    result = classify(jobs, expected_legs=1)
    assert result.verdict == "blocked"


def test_main_exits_zero_and_warns_once_per_starved_leg(tmp_path, capsys):
    path = _jobs_file(tmp_path, _rc12_jobs())
    assert main(["--jobs", path, "--legs", "12"]) == 0
    out = capsys.readouterr().out
    assert "verdict=starved" in out
    assert out.count("::warning::macOS source leg") == 12
    assert "release proceeds without tested macOS artifacts" in out


def test_main_exits_one_and_reports_the_blocked_leg(tmp_path, capsys):
    jobs = _rc12_jobs()
    jobs[0] = _entry(SCRIPT_LEGS[0], "install & update / install & update",
                     "failure", 5)
    path = _jobs_file(tmp_path, jobs)
    assert main(["--jobs", path, "--legs", "12"]) == 1
    out = capsys.readouterr().out
    assert "verdict=blocked" in out
    assert f"::error::macOS source leg {SCRIPT_LEGS[0]}" in out
