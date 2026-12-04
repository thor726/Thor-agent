"""Starved-vs-failed classification for the macOS release gates.

Covers the shared classifier (``scripts/ci/macos_starved.py``) that the
downstream gates use when a macOS leg never got a runner: the darwin
bundle build and smoke inside ``desktop-bundled-release.yml``, the
candidate manifest and acceptance gate in ``scripts/releases/stable.py``,
and the ``tests-os`` leg of the CI aggregate gate. Fixtures rebuild the
rc.12 run (47161995973) shapes: a darwin build leg ``cancelled`` with 0
steps, a smoke that never ran, install-E2E macOS legs that never ran, a
pm-bundle darwin leg that never ran, and macOS-only test legs that never
ran — each paired with the same leg having run and failed, which must
still block the release.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.ci import macos_starved

CALL = "Build signed release candidates (darwin-arm64)"
BUILD_RELEASE = f"{CALL} / bundled darwin-arm64 (darwin-arm64, macos-15)"
BUILD_COMMIT = f"{CALL} / bundled darwin-arm64 (commit)"
SMOKE_CALL = f"{CALL} / Smoke macOS arm64 dmg/zip"
SMOKE_DMG = f"{SMOKE_CALL} (dmg) / macOS install and chat"
SMOKE_ZIP = f"{SMOKE_CALL} (zip) / macOS install and chat"
SMOKE_VALIDATE = f"{SMOKE_CALL} / Require a supported native smoke target"


def job(name, conclusion, steps=0):
    return {"name": name, "conclusion": conclusion, "steps": steps}


DARWIN_BUILD_STARVED = [
    job(BUILD_RELEASE, "cancelled", 0),
    job(BUILD_COMMIT, "skipped", 0),
]
DARWIN_BUILD_FAILED = [
    job(BUILD_RELEASE, "failure", 5),
    job(BUILD_COMMIT, "skipped", 0),
]
DARWIN_BUILD_PASSED = [
    job(BUILD_RELEASE, "success", 21),
    job(BUILD_COMMIT, "skipped", 0),
]
SMOKE_STARVED = [
    job(SMOKE_DMG, "cancelled", 0),
    job(SMOKE_ZIP, "cancelled", 0),
    job(SMOKE_VALIDATE, "success", 3),
]
SMOKE_PASSED = [
    job(SMOKE_DMG, "success", 9),
    job(SMOKE_ZIP, "success", 9),
    job(SMOKE_VALIDATE, "success", 3),
]
SMOKE_FAILED = [
    job(SMOKE_DMG, "failure", 12),
    job(SMOKE_ZIP, "success", 9),
    job(SMOKE_VALIDATE, "success", 3),
]


def test_entries_starved_only_when_nothing_ran_a_step():
    assert macos_starved.classify_entries(
        [job("a", "cancelled", 0), job("b", "skipped", 0)]).verdict == "starved"
    assert macos_starved.classify_entries(
        [job("a", "cancelled", 0), job("b", "success", 4)]).verdict == "pass"
    blocked = macos_starved.classify_entries([job("a", "cancelled", 3)])
    assert blocked.verdict == "blocked"
    assert "cancelled after 3 step(s)" in blocked.blocked_reasons[0]
    assert macos_starved.classify_entries([job("a", "failure", 0)]).verdict == "blocked"
    assert macos_starved.classify_entries([]).verdict == "unknown"
    assert macos_starved.classify_entries([job("a", None, 0)]).verdict == "blocked"


def test_build_starved_when_the_selected_leg_never_got_a_runner():
    result = macos_starved.classify_build(DARWIN_BUILD_STARVED, selected="release")
    assert result.verdict == "starved"
    assert result.starved == ("bundled darwin-arm64",)


def test_build_blocked_when_the_selected_leg_ran_and_failed():
    result = macos_starved.classify_build(DARWIN_BUILD_FAILED, selected="release")
    assert result.verdict == "blocked"
    assert "failed" in result.blocked_reasons[0]


def test_build_blocked_when_the_other_trust_branch_ran_too():
    both_ran = [job(BUILD_RELEASE, "success", 21), job(BUILD_COMMIT, "success", 21)]
    result = macos_starved.classify_build(both_ran, selected="release")
    assert result.verdict == "blocked"
    assert "trust branch" in result.reason


def test_build_unknown_when_no_darwin_leg_is_found():
    assert macos_starved.classify_build([], selected="release").verdict == "unknown"
    assert macos_starved.classify_build(
        [job("unrelated", "success", 1)], selected="release").verdict == "unknown"


def test_smoke_starved_ignores_the_ubuntu_validate_job():
    # The smoke call's validate job runs on ubuntu and succeeds even when
    # the macOS legs starve; only the native legs decide the verdict.
    result = macos_starved.classify_smoke(SMOKE_STARVED)
    assert result.verdict == "starved"
    assert result.starved == ("Smoke macOS arm64 dmg/zip (dmg)",
                              "Smoke macOS arm64 dmg/zip (zip)")


def test_smoke_matches_an_unsuffixed_call_segment():
    # A skipped matrix call lists once without the format suffix.
    jobs = [job(f"{SMOKE_CALL} / macOS install and chat", "cancelled", 0)]
    result = macos_starved.classify_smoke(jobs)
    assert result.verdict == "starved"
    assert result.starved == ("Smoke macOS arm64 dmg/zip",)


def test_smoke_passed_and_failed():
    assert macos_starved.classify_smoke(SMOKE_PASSED).verdict == "pass"
    assert macos_starved.classify_smoke(SMOKE_FAILED).verdict == "blocked"


def test_smoke_unknown_when_no_native_leg_ran():
    assert macos_starved.classify_smoke(
        [job(SMOKE_VALIDATE, "success", 3)]).verdict == "unknown"
    assert macos_starved.classify_smoke([]).verdict == "unknown"


def test_darwin_call_starved_when_the_build_starved_and_no_smoke_ran():
    jobs = DARWIN_BUILD_STARVED + [job(SMOKE_CALL, "skipped", 0)]
    assert macos_starved.classify_darwin_call(jobs).verdict == "starved"


def test_darwin_call_starved_when_the_build_passed_but_the_smoke_starved():
    jobs = DARWIN_BUILD_PASSED + SMOKE_STARVED
    assert macos_starved.classify_darwin_call(jobs).verdict == "starved"


def test_darwin_call_passed_when_build_and_smoke_passed():
    jobs = DARWIN_BUILD_PASSED + SMOKE_PASSED
    assert macos_starved.classify_darwin_call(jobs).verdict == "pass"


def test_darwin_call_passed_when_an_unsigned_build_and_smoke_passed():
    """An unsigned darwin leg that ran and passed is a pass, never a starved
    leg excused for lack of a runner: the classifier reads only job
    conclusions, so the unsigned-first policy (4 Dec 2026) cannot turn a
    tested unsigned artifact into an untested one in the downstream gates.
    The downstream excuse only fires for a call the classifier proves
    starved, and a successful unsigned call is not one."""
    jobs = DARWIN_BUILD_PASSED + SMOKE_PASSED
    result = macos_starved.classify_darwin_call(jobs)
    assert result.verdict == "pass"
    assert not result.starved


def test_darwin_call_blocked_when_a_leg_ran_and_failed():
    jobs = DARWIN_BUILD_FAILED + [job(SMOKE_CALL, "skipped", 0)]
    assert macos_starved.classify_darwin_call(jobs).verdict == "blocked"
    jobs = DARWIN_BUILD_PASSED + SMOKE_FAILED
    assert macos_starved.classify_darwin_call(jobs).verdict == "blocked"


def test_darwin_call_unknown_when_the_smoke_should_have_run_but_did_not():
    # Build passed, smoke absent, no skip-tests signal: something else is
    # wrong, so the gate fails closed instead of assuming starvation.
    assert macos_starved.classify_darwin_call(DARWIN_BUILD_PASSED).verdict == "unknown"


def _install_e2e_jobs(*macos, source_gate="success", extra=()):
    jobs = [job(f"Install and update E2E / macos: leg-{i} / install & update", conclusion, steps)
            for i, (conclusion, steps) in enumerate(macos)]
    jobs.append(job("Install and update E2E / Source matrix gate", source_gate, 4))
    jobs.extend(extra)
    return jobs


def test_install_e2e_starved_when_gate_passed_and_legs_never_ran():
    jobs = _install_e2e_jobs(("cancelled", 0), ("cancelled", 0), ("skipped", 0))
    assert macos_starved.classify_install_e2e(jobs).verdict == "starved"


def test_install_e2e_blocked_when_its_gate_failed():
    jobs = _install_e2e_jobs(("cancelled", 0), source_gate="failure")
    assert macos_starved.classify_install_e2e(jobs).verdict == "blocked"


def test_install_e2e_blocked_when_a_leg_ran_and_failed():
    jobs = _install_e2e_jobs(("cancelled", 0), ("failure", 7))
    assert macos_starved.classify_install_e2e(jobs).verdict == "blocked"


def test_install_e2e_blocked_when_an_unrelated_job_in_the_call_failed():
    jobs = _install_e2e_jobs(("cancelled", 0), extra=[
        job("Install and update E2E / Result chart", "failure", 2)])
    assert macos_starved.classify_install_e2e(jobs).verdict == "blocked"


def test_install_e2e_unknown_when_no_macos_leg_is_found():
    jobs = _install_e2e_jobs(source_gate="success")
    assert macos_starved.classify_install_e2e(jobs).verdict == "unknown"


def _pm_bundle_jobs(darwin=("cancelled", 0), win32=("success", 11)):
    return [
        job("pm-bundle / bundle darwin-arm64", *darwin),
        job("pm-bundle / bundle win32-x64", *win32),
        job("pm-bundle / bundle win32-arm64", *win32),
    ]


def test_pm_bundle_starved_when_only_the_darwin_leg_never_ran():
    assert macos_starved.classify_pm_bundle(_pm_bundle_jobs()).verdict == "starved"


def test_pm_bundle_blocked_when_a_windows_leg_failed():
    jobs = _pm_bundle_jobs(win32=("failure", 11))
    assert macos_starved.classify_pm_bundle(jobs).verdict == "blocked"


def test_pm_bundle_blocked_when_the_darwin_leg_ran_and_failed():
    jobs = _pm_bundle_jobs(darwin=("failure", 9))
    assert macos_starved.classify_pm_bundle(jobs).verdict == "blocked"


def _tests_os_jobs(macos=("cancelled", 0), windows=("success", 6)):
    return [
        job("tests-os / macOS-only tests (1/2)", *macos),
        job("tests-os / macOS-only tests (2/2)", *macos),
        job("tests-os / Windows-only tests", *windows),
        job("tests-os / Windows-only tests (arm64, 1/2)", *windows),
        job("tests-os / Windows-only tests (arm64, 2/2)", *windows),
    ]


def test_tests_os_starved_when_only_the_macos_legs_never_ran():
    assert macos_starved.classify_tests_os(_tests_os_jobs()).verdict == "starved"


def test_tests_os_blocked_when_a_windows_leg_failed():
    jobs = _tests_os_jobs(windows=("failure", 6))
    assert macos_starved.classify_tests_os(jobs).verdict == "blocked"


def test_tests_os_blocked_when_a_macos_leg_ran_and_failed():
    jobs = _tests_os_jobs(macos=("failure", 6))
    assert macos_starved.classify_tests_os(jobs).verdict == "blocked"


def test_tests_os_passed_when_every_leg_passed():
    jobs = _tests_os_jobs(macos=("success", 6))
    assert macos_starved.classify_tests_os(jobs).verdict == "pass"


def _write_ndjson(path: Path, jobs) -> Path:
    path.write_text("".join(json.dumps(entry) + "\n" for entry in jobs), encoding="utf-8")
    return path


def test_cli_build_starved_passes_with_warnings(tmp_path, capsys, monkeypatch):
    ndjson = _write_ndjson(tmp_path / "jobs.ndjson", DARWIN_BUILD_STARVED)
    out = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    assert macos_starved.main(
        ["--mode", "build", "--selected", "release", "--jobs", str(ndjson),
         "--output-name", "starved"]) == 0
    text = capsys.readouterr().out
    assert "verdict=starved" in text
    assert text.count("::warning::") >= 1
    assert out.read_text(encoding="utf-8") == "starved=starved\n"


def test_cli_build_starved_writes_a_boolean_with_output_value_starved(tmp_path, monkeypatch):
    ndjson = _write_ndjson(tmp_path / "jobs.ndjson", DARWIN_BUILD_STARVED)
    out = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    assert macos_starved.main(
        ["--mode", "build", "--selected", "release", "--jobs", str(ndjson),
         "--output-name", "starved", "--output-value", "starved"]) == 0
    assert out.read_text(encoding="utf-8") == "starved=true\n"


def test_cli_build_blocked_fails(tmp_path, capsys):
    ndjson = _write_ndjson(tmp_path / "jobs.ndjson", DARWIN_BUILD_FAILED)
    assert macos_starved.main(
        ["--mode", "build", "--selected", "release", "--jobs", str(ndjson)]) == 1
    assert "::error::" in capsys.readouterr().out


def test_cli_build_passed_leg_still_fails_when_the_trust_check_failed(tmp_path, capsys):
    # The build-result job only classifies when the selected build did not
    # succeed, so a passing leg here means the trust-branch check failed
    # another way: still blocked.
    ndjson = _write_ndjson(tmp_path / "jobs.ndjson", DARWIN_BUILD_PASSED)
    assert macos_starved.main(
        ["--mode", "build", "--selected", "release", "--jobs", str(ndjson)]) == 1
    assert "trust-branch" in capsys.readouterr().out


def test_cli_smoke_starved_and_tests_os_starved_pass(tmp_path, capsys):
    ndjson = _write_ndjson(tmp_path / "jobs.ndjson", SMOKE_STARVED)
    assert macos_starved.main(["--mode", "smoke", "--jobs", str(ndjson)]) == 0
    assert "verdict=starved" in capsys.readouterr().out
    ndjson = _write_ndjson(tmp_path / "jobs.ndjson", _tests_os_jobs())
    assert macos_starved.main(["--mode", "tests-os", "--jobs", str(ndjson)]) == 0
    assert "verdict=starved" in capsys.readouterr().out


def test_cli_unreadable_jobs_fails_closed(capsys):
    assert macos_starved.main(["--mode", "build", "--jobs", "/nonexistent/jobs.ndjson"]) == 2
    assert "::error::" in capsys.readouterr().out


def test_fetch_run_jobs_fails_closed_without_run_coordinates():
    with pytest.raises(RuntimeError, match="missing GITHUB_REPOSITORY"):
        macos_starved.fetch_run_jobs("", "")


def test_fetch_run_jobs_uses_the_paginated_jobs_api(monkeypatch):
    calls = []

    class Result:
        returncode = 0
        stdout = '{"name": "a", "conclusion": "success", "steps": 1}\n'
        stderr = ""

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return Result()

    monkeypatch.setattr(macos_starved.subprocess, "run", fake_run)
    assert macos_starved.fetch_run_jobs("thor726/Thor-agent", 47161995973) == [
        {"name": "a", "conclusion": "success", "steps": 1}]
    assert calls[0][:3] == ["gh", "api", "repos/thor726/Thor-agent/actions/runs/47161995973/jobs?per_page=100"]
    assert "--paginate" in calls[0]


def test_fetch_run_jobs_failure_raises(monkeypatch):
    class Result:
        returncode = 1
        stdout = ""
        stderr = "API rate limit exceeded"

    monkeypatch.setattr(macos_starved.subprocess, "run", lambda argv, **kwargs: Result())
    with pytest.raises(RuntimeError, match="gh api jobs list failed"):
        macos_starved.fetch_run_jobs("thor726/Thor-agent", 1)
