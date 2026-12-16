"""Duration-aware per-file timeout scaling in scripts/run_tests_parallel.py.

The flat --file-timeout cap (default 300s) falsely SIGKILL'd
known-slow large-collection files under CI load, then the automatic
retry passed — manufacturing FLAKY reports for healthy files
(tests/test_thor_state.py, 2026-08-18 on main). The scaler gives a
file max(flat_cap, 3 × last observed duration) and never lowers the cap.
Only first-attempt-clean durations feed the cache, so a hang can never
compound its own bound.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
_RUNNER_PATH = REPO_ROOT / "scripts" / "run_tests_parallel.py"


def _load_runner():
    spec = importlib.util.spec_from_file_location("run_tests_parallel", _RUNNER_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_scaler_never_lowers_the_flat_cap() -> None:
    mod = _load_runner()
    uncached = REPO_ROOT / "tests" / "test_example.py"
    fast = REPO_ROOT / "tests" / "test_fast.py"
    zero = REPO_ROOT / "tests" / "test_zero.py"
    durations = {
        mod._format_file(fast, REPO_ROOT): 4.2,
        mod._format_file(zero, REPO_ROOT): 0.0,
    }
    assert mod._effective_file_timeout(uncached, REPO_ROOT, 300.0, None) == 300.0
    assert mod._effective_file_timeout(uncached, REPO_ROOT, 300.0, durations) == 300.0
    assert mod._effective_file_timeout(fast, REPO_ROOT, 300.0, durations) == 300.0
    assert mod._effective_file_timeout(zero, REPO_ROOT, 300.0, durations) == 300.0


def test_slow_file_gets_proportional_headroom() -> None:
    mod = _load_runner()
    f = REPO_ROOT / "tests" / "test_thor_state.py"
    durations = {mod._format_file(f, REPO_ROOT): 205.0}
    # 205s last run → 615s bound: a load-dilated healthy run survives,
    # a genuine hang is still killed.
    assert mod._effective_file_timeout(f, REPO_ROOT, 300.0, durations) == 615.0


def test_windows_install_update_e2e_files_get_measured_overrides() -> None:
    """rc.10 run 46863234956: the crash-cells file was SIGKILL'd at the 3600 s flat
    cap mid-fixture and the interpreter file at 3603 s; the split files and the
    interpreter file carry measured per-file caps in _FILE_TIMEOUT_OVERRIDES.

    rc.11 run 47096746988, job 144222668228: the caps still did not fit the loaded
    release runner — both crash files hit 6000 s mid-fixture, damaged_checkout and
    fresh_install_update hit the 3600 s flat cap with zero tests done (their fixtures
    run one to two full installs plus gateway-phase updates), and the interpreter
    file's worst case grew with the gateway-phase lock cap (see _machine.py).

    rc.12 run 47161995973, job 144452235577: 31 tests passed, 0 failed — three files
    were SIGKILL'd at their caps with no assertion failure (git_and_holders and
    pause_durable at the 3600 s flat cap mid-fixture, damaged_checkout at its
    5400 s cap with all 3 tests PASSED and teardown unfinished), and two siblings
    passed with almost no margin (gateway_across_update 3550.2 s, update_lock_tree
    3222.2 s). The caps below are the measured kill points plus headroom (see
    _FILE_TIMEOUT_OVERRIDES).

    rc.13 run 47231143019: test_paths_and_acls.py was SIGKILL'd at the 3600 s flat
    cap with zero tests done (install plus the job-wide gateway-phase lock wait),
    and test_update_lock_tree.py passed in 3258.7 s but its (a) update waited
    1069.9 s on that lock — worst case install ~1900 s + lock cap 3600 s +
    updates/teardown ~700 s is ~6200 s, so both files carry the 7200 s bound.

    CI 49617712646: test_pause_custody.py was SIGKILL'd at the 3600 s flat cap
    (six cells, real install plus gateway restart per cell, no assertion
    failure) because it never entered the override table; its heavy siblings
    test_update_spares_other_installs.py (two real installs) and
    test_upgrade_over_old_gateway.py (eleven tests, old-release install plus
    update) passed that run on the flat cap with the same worst case. All
    three now carry the 7200 s bound."""
    mod = _load_runner()
    expected = {
        "tests/e2e/core/windows_update/test_crash_cells.py": 7200.0,
        "tests/e2e/core/windows_update/test_crash_cells_mid_git.py": 7200.0,
        "tests/e2e/core/windows_update/test_damaged_checkout.py": 7200.0,
        "tests/e2e/core/windows_update/test_fresh_install_update.py": 5400.0,
        "tests/e2e/core/windows_update/test_git_and_holders.py": 5400.0,
        "tests/e2e/core/windows_update/test_pause_durable.py": 7200.0,
        "tests/e2e/core/windows_update/test_gateway_across_update.py": 7200.0,
        "tests/e2e/core/windows_update/test_pause_custody.py": 7200.0,
        "tests/e2e/core/windows_update/test_update_spares_other_installs.py": 7200.0,
        "tests/e2e/core/windows_update/test_upgrade_over_old_gateway.py": 7200.0,
        "tests/e2e/core/windows_update/test_update_lock_tree.py": 7200.0,
        "tests/e2e/core/windows_update/test_paths_and_acls.py": 7200.0,
        "tests/e2e/core/windows_update/test_interpreter.py": 7200.0,
    }
    # CI 49726582229: two unit-lane files SIGKILL'd at the 600 s flat cap
    # with no assertion failure (see _FILE_TIMEOUT_OVERRIDES).
    unit_expected = {
        "tests/agent/test_error_classifier.py": 900.0,
        "tests/gateway/test_managed_worker_lineage.py": 1200.0,
    }
    for rel, bound in unit_expected.items():
        assert mod._effective_file_timeout(REPO_ROOT / rel, REPO_ROOT, 600.0, None) == bound
    for rel, bound in expected.items():
        assert mod._effective_file_timeout(REPO_ROOT / rel, REPO_ROOT, 3600.0, None) == bound


def test_only_first_attempt_clean_durations_feed_the_cache() -> None:
    """A timed-out or retried file must not raise its own future bound."""
    mod = _load_runner()
    clean = REPO_ROOT / "tests" / "test_clean.py"
    hung = REPO_ROOT / "tests" / "test_hung.py"
    flaky = REPO_ROOT / "tests" / "test_flaky.py"
    file_times = [(clean, 12.0), (hung, 300.4), (flaky, 250.0)]
    failures = [(hung, "(300s exceeded; process tree SIGKILL'd)", {})]
    flaky_results = [(flaky, "⚠ FLAKY: failed on attempt 1, passed on retry")]

    kept = mod._clean_pass_durations(file_times, failures, flaky_results)

    assert kept == [(clean, 12.0)]


def test_corrupt_duration_cache_falls_back_empty_and_names_the_error(tmp_path, capsys) -> None:
    """A torn or hand-edited ``test_durations.json`` must not poison the run:
    the reader falls back to an empty cache (cold LPT, flat caps) and says
    WHY, so the next save can rewrite a valid cache. Regression: the error
    line printed the literal text ``{e}`` — the exception was never
    interpolated, so a corrupt cache failed silently."""
    mod = _load_runner()
    (tmp_path / "test_durations.json").write_text("{not json", encoding="utf-8")

    assert mod._load_durations(tmp_path) == {}

    out = capsys.readouterr().out
    assert "Failed to load json durations file" in out
    assert "{e}" not in out
    assert "Expecting property name" in out
