"""Windows source-gate decision: a Windows-less release must not block on Windows legs.

Regression for rc.14 (run 47341056810): the release was cut
``--without windows --without windows-store`` and the source gate still
failed with ``WINDOWS source matrix result=failure (legs=72)`` over
install.ps1 legs that timed out on the runner. The decision under test
must forgive that aggregate exactly when the claim's windows lane is
off — and never when it is on, so a Windows failure still blocks a
release that ships Windows.
"""
from __future__ import annotations

import pytest

from scripts.ci.windows_source_gate import decide, main


def test_rc14_replay_is_forgiven_when_the_windows_lane_is_off():
    verdict = decide("failure", 72, windows_lane_on=False)
    assert verdict.verdict == "forgiven"
    assert "not tested" in verdict.reason


def test_the_same_failure_blocks_when_the_windows_lane_is_on():
    verdict = decide("failure", 72, windows_lane_on=True)
    assert verdict.verdict == "blocked"
    assert "failure" in verdict.reason


def test_a_skipped_empty_matrix_is_forgiven_when_the_lane_is_off():
    # The workflow generates no Windows legs when the lane is off, so the
    # aggregate arrives skipped with 0 legs: that is the expected shape,
    # not a partial matrix.
    assert decide("skipped", 0, windows_lane_on=False).verdict == "forgiven"


def test_a_skipped_empty_matrix_still_blocks_when_the_lane_is_on():
    assert decide("skipped", 0, windows_lane_on=True).verdict == "blocked"


def test_passing_legs_pass_with_either_lane():
    assert decide("success", 72, windows_lane_on=True).verdict == "pass"
    assert decide("success", 72, windows_lane_on=False).verdict == "pass"


def test_success_without_legs_blocks_when_the_lane_is_on():
    assert decide("success", 0, windows_lane_on=True).verdict == "blocked"


def test_a_cancelled_matrix_blocks_when_the_lane_is_on():
    assert decide("cancelled", 72, windows_lane_on=True).verdict == "blocked"


def test_cli_forgives_the_rc14_aggregate_and_warns(capsys):
    assert main(["--result", "failure", "--legs", "72",
                 "--windows-lane", "false"]) == 0
    out = capsys.readouterr().out
    assert "WINDOWS source matrix forgiven" in out
    assert "not tested" in out


def test_cli_blocks_the_same_aggregate_with_the_lane_on(capsys):
    assert main(["--result", "failure", "--legs", "72",
                 "--windows-lane", "true"]) == 1
    assert "::error::WINDOWS source matrix" in capsys.readouterr().out


def test_cli_defaults_to_the_strict_gate_when_the_lane_is_missing():
    # A caller that forgets to pass the lane keeps the strict gate: the
    # default must never forgive.
    assert main(["--result", "failure", "--legs", "72"]) == 1


def test_cli_refuses_an_unparsable_lane_flag():
    with pytest.raises(SystemExit) as excinfo:
        main(["--result", "failure", "--legs", "72", "--windows-lane", "maybe"])
    assert excinfo.value.code == 2
