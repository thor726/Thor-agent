"""The source matrix gate forgives Windows exactly when the windows lane is off.

Regression for rc.14 (run 47341056810): the release was cut
``--without windows --without windows-store`` and the gate still failed
with ``WINDOWS source matrix result=failure (legs=72)`` over install.ps1
legs that timed out on the runner. The gate script under test must pass
that aggregate when the claim's windows lane is off — and still fail it
when the lane is on, so a Windows failure blocks a release that ships
Windows. macOS is green in every case here, so the macOS classifier is
never invoked: this test is about the Windows branch only.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import thor_yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/install-e2e.yml"


def _matrix(prefix: str, legs: int) -> str:
    return json.dumps({"include": [{"name": f"{prefix} leg {i}"} for i in range(legs)]})


def _gate_script() -> str:
    jobs = thor_yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    step = next(step for step in jobs["source-gate"]["steps"]
                if step.get("name") == "Evaluate source legs")
    return step["run"]


def _run_gate(*, windows_result: str, windows_legs: int,
              windows_lane: str | None, linux_result: str = "success") -> subprocess.CompletedProcess:
    env = {
        "LINUX": linux_result,
        "WINDOWS": windows_result,
        "MACOS": "success",
        "LINUX_MATRIX": _matrix("linux", 32),
        "WINDOWS_MATRIX": _matrix("windows", windows_legs),
        "MACOS_MATRIX": _matrix("macos", 12),
        "PATH": "/usr/bin:/bin",
    }
    if windows_lane is not None:
        env["WINDOWS_LANE"] = windows_lane
    return subprocess.run(["bash", "-e", "-o", "pipefail", "-c", _gate_script()],
                          env=env, capture_output=True, text=True, encoding="utf-8",
                          cwd=ROOT, check=False)


@pytest.mark.platforms("posix")
def test_rc14_replay_passes_when_the_windows_lane_is_off():
    ran = _run_gate(windows_result="failure", windows_legs=72, windows_lane="false")
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert "WINDOWS source matrix forgiven" in ran.stdout
    assert "not tested" in ran.stdout


@pytest.mark.platforms("posix")
def test_the_same_aggregate_fails_when_the_windows_lane_is_on():
    ran = _run_gate(windows_result="failure", windows_legs=72, windows_lane="true")
    assert ran.returncode == 1
    assert "::error::WINDOWS source matrix" in ran.stdout


@pytest.mark.platforms("posix")
def test_a_skipped_empty_matrix_passes_when_the_lane_is_off():
    # The generator emits no Windows legs when the lane is off, so the
    # aggregate arrives skipped with 0 legs: that is the expected shape.
    ran = _run_gate(windows_result="skipped", windows_legs=0, windows_lane="false")
    assert ran.returncode == 0, ran.stdout + ran.stderr


@pytest.mark.platforms("posix")
def test_a_missing_lane_flag_keeps_the_strict_gate():
    ran = _run_gate(windows_result="failure", windows_legs=72, windows_lane=None)
    assert ran.returncode == 1
    assert "::error::WINDOWS source matrix" in ran.stdout


@pytest.mark.platforms("posix")
def test_linux_still_blocks_with_the_windows_lane_off():
    ran = _run_gate(windows_result="failure", windows_legs=72,
                    windows_lane="false", linux_result="failure")
    assert ran.returncode == 1
    assert "::error::LINUX source matrix" in ran.stdout
