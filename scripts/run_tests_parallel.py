#!/usr/bin/env python3
# health: allow FILE_LINES -- rc.17h file-timeout overrides (+33 lines): 5 files hit the 600s flat cap / 1144s scaler bound under load; the override table grows by design
"""Per-file parallel test runner.

The minimum-viable replacement for pytest-xdist + a subprocess-isolation
plugin. Discovers test files under ``tests/`` (excluding integration/e2e
unless explicitly requested), then runs one ``python -m pytest <file>``
subprocess per file, with bounded parallelism (default: ``os.cpu_count()``).

Why per-file rather than per-test?
    Per-test spawn overhead (~250ms × 17k tests = 70min CPU minimum)
    swamped the actual work. Per-file spawn (~250ms × ~850 files = ~3.5min)
    fits in the budget while still giving every file a fresh Python
    interpreter — the only isolation boundary that actually matters
    (cross-file module-level state leakage was the original flake source;
    intra-file state is the test author's responsibility).

Why drop xdist entirely?
    xdist's persistent workers accumulate state across files, which is
    exactly the leakage we wanted to fix. xdist also adds complexity
    (loadfile vs loadscope, --max-worker-restart, internal control plane)
    that we don't need when the unit of work is "run pytest on one file".
    A subprocess.Popen pool gated by a semaphore is ~60 lines and does
    the job.

Usage:
    python scripts/run_tests_parallel.py [pytest_args...]

    Common pytest args pass through to each per-file pytest invocation
    (e.g. ``-q``, ``-v``, ``-x``, ``--tb=long``, ``-k 'pattern'``, ``--lf``)
    with no special separator — a bare ``-q`` "just works". Anything after
    a literal ``--`` is also passed through, and stacks with bare flags.
    ``-h``/``--help`` prints this usage; a bare flag pytest does not know
    (a typo like ``--jbs``) is a usage error here rather than a per-file
    pytest failure. Tokens after ``--`` are never validated.

Environment:
    THOR_TEST_WORKERS  Override worker count (default: os.cpu_count())
    THOR_TEST_PATHS    Override discovery roots (colon-sep; on Windows
                         ';' also works and drive letters are handled;
                         default: 'tests')

Exit code: 0 if every file's pytest exited 0; 1 otherwise.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, Future
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

# The CI lane selector owns the platforms() spec resolver; share it so the
# "skipped on this host" note and the lanes can never disagree.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.ci.list_os_marked_tests import gated_specs, spec_hosts
from scripts.run_tests_launch import start_pytest


def _sweep_killed_run_roots(root: str) -> None:
    """Remove per-file temp roots older runs left behind. Each attempt deletes its own root
    in ``finally``, but a runner that is SIGKILLed (a tool timeout, a stray pkill) never gets
    there and leaks one root per in-flight worker; nothing else looks at this directory, so
    983 of them (3.4 GB) accumulated on one host in three days. Idle for a day = dead."""
    try:
        from thor_constants_scratch import prune_idle_entries
    except ImportError:  # runner invoked from outside the repo root
        return
    prune_idle_entries(Path(root), 24, frozenset())


def _rmtree_force(path: str) -> None:
    def _chmod_retry(fn, p, _exc):
        try:
            os.chmod(os.path.dirname(p) if fn is os.rmdir or fn is os.listdir else p, 0o700)
            os.chmod(p, 0o700)
            fn(p)
        except OSError:
            pass
    shutil.rmtree(path, onerror=_chmod_retry)

def _runner_scratch_root() -> str:
    """Per-run temp roots live on DISK, never the system temp dir: a full-suite run writes
    gigabytes of tmp_path fixtures and /tmp is RAM-backed tmpfs on many Linux hosts. /var/tmp is
    the FHS disk-backed temp root and is used because the alternatives fail tests that assume
    the root's shape: under the Thor home conftest relocates the basetemp; under a dot-dir
    (~/.cache) the hidden-dir search tests see every fixture as hidden; anything longer than
    the old /tmp root pushes AF_UNIX test sockets past sun_path.

    The name is per-USER because a fixed literal in a world-writable sticky dir belongs to
    whoever created it first: a root-owned root (a container or system-service run) makes every
    later makedirs/mkdtemp here fail with EPERM for every other user on the host, with no way
    back that does not need root. Keying by uid means no run is blocked by another's leftovers.
    """
    name = "thor-pytest" + (f"-{os.getuid()}" if hasattr(os, "getuid") else "")
    if os.name == "nt" or not os.path.isdir("/var/tmp"):  # no-tmp: ok — probing the disk-backed FHS root
        root = os.path.join(tempfile.gettempdir(), name)
    else:
        root = f"/var/tmp/{name}"  # no-tmp: ok — /var/tmp is disk-backed by FHS, never tmpfs
    os.makedirs(root, exist_ok=True)
    return root



# Default test discovery roots.
_DEFAULT_ROOTS = ["tests"]

# Directories to skip during discovery — these suites require real
# external services (a model gateway, a docker daemon with a prebuilt
# image, etc.) and are run in their own dedicated CI jobs:
#
#   tests/e2e/         — .github/workflows/tests.yml :: e2e job
#   tests/integration/ — historical; legacy --ignore flags
#   tests/docker/      — .github/workflows/docker.yml ::
#                        build-amd64 job (runs against the freshly-loaded
#                        thorlabs29/thor-agent:test image, via
#                        ``THOR_TEST_IMAGE`` so the fixture skips
#                        rebuild). The full pytest-shard runner can't
#                        host these because the session-scoped
#                        ``built_image`` fixture would do a 3-7min
#                        ``docker build``,
#                        so the build is guaranteed to die in fixture
#                        setup. The dedicated job sidesteps both costs.
_SKIP_PARTS = {"integration", "e2e", "docker"}

# Per-file wall-clock cap. Override
# via --file-timeout or THOR_TEST_FILE_TIMEOUT.
#
# Set to 300s (5 min) deliberately generous: the per-test subprocess
# isolation plugin spawns a fresh Python process per test, so a
# large-collection file pays N × (interpreter startup + import) of
# overhead before any test logic runs — and that overhead dilates under
# load on shared CI runners, producing false "no tests ran" timeouts on
# files that finish in ~100s on a quiet box. The Docker build matrix jobs
# take 7-10 min anyway, so this headroom costs nothing on total CI wall
# time while keeping a genuinely hung file bounded.
_DEFAULT_FILE_TIMEOUT_SECONDS = 300.0

# Per-file wall-clock caps for files whose healthy runtime legitimately
# exceeds the flat cap. Keys are repo-relative POSIX paths.
#
# Why a table instead of the duration cache: the cache scaler
# (``_effective_file_timeout``) can only learn from a file that passed on
# its first attempt, and the Windows-only lane (``tests-os.yml``) never
# restores ``test_durations.json`` — so a file the flat cap SIGKILLs can
# never earn a higher bound on its own. Each entry below is a file rc.6
# (run 46403960750, job 141797620797) killed at exactly 300s while every
# test it had reached was passing; the value is the measured run rate
# plus headroom, never a guess. A genuinely hung file is still killed,
# just at its own bound; remove an entry once the file is fast again.
_FILE_TIMEOUT_OVERRIDES: dict[str, float] = {
    # 36 selected tests on Windows; 8 ran in 305.6s (~36s each — every
    # test replays the whole CI dispatch graph through real bash/python
    # subprocesses). The remaining 28 include 24 replay-mutation params
    # that each run the replay twice, so ~1550s expected; 1800s headroom.
    "tests/ci/test_update_ci_routing.py": 1800.0,
    # CI 49726582229 (Python 2/3, 32 workers): both files SIGKILL'd at the
    # 600 s flat cap with every reached test passing. error_classifier is
    # 139 tests and was past 93% at the kill; 900 s is the kill point plus
    # 50% headroom. managed_worker_lineage spawns a real gateway daemon per
    # case (7 cases, 3 done + 2 xfail at the kill; healthy cached duration
    # 242 s unloaded, but the shard did not restore the cache so the flat
    # cap applied); 1200 s covers the remaining cases at the measured rate.
    "tests/agent/test_error_classifier.py": 900.0,
    "tests/gateway/test_managed_worker_lineage.py": 1200.0,
    # 19 real-PowerShell tests; 18 passed in ~290s (~17s each, cold
    # windows.ps1 starts under 16-worker load). The last test's own
    # deadlines sum to ~360s worst case, so ~650s worst case for the
    # file; 900s covers that with headroom.
    "tests/scripts/desktop_update/test_desktop_update_windows_marker.py": 900.0,
    # 8 suite params; 7 ran in ~300s (~43s each — cold powershell/pwsh
    # under load; the utf8 suite runs twice under 5.1 over 3 code pages).
    # The 8th param never started; ~400s expected, 600s headroom, matching
    # the per-suite 600s the test itself already allows.
    "tests/scripts/install/test_install_ps1_script_suites.py": 600.0,
    # Test 1 alone exceeded 300s: it downloads + extracts the PortableGit
    # self-extractor TWICE (once, then again after deleting
    # git-remote-https to prove the restore). Its own subprocess bound is
    # 1800s; 900s covers two download+extract cycles with headroom.
    "tests/scripts/install/test_install_ps1_pinned_git_extract.py": 900.0,
    # rc.10 run 46863234956, Windows install + update E2E job: the six-cell file
    # was SIGKILL'd at the 3600 s flat cap mid-fixture (only ~2-4 cells done)
    # after installs of 496-1705 s on the loaded release runner and gateway-phase
    # lock waits to 1451 s; the slowest passing sibling took 3511 s. The cells
    # are split three per file (test_crash_cells_mid_git.py holds the held-write
    # cells), so each file is a ~1700 s install + three cells. rc.11 run
    # 47096746988, job 144222668228: both files still hit the 6000 s cap
    # mid-fixture on the loaded release runner (installs to ~1900 s, lock waits
    # to ~1500 s); 7200 s is the measured ~5500 s journey plus ~30% for that
    # dilation, and the crash-cells job's 150-min timeout still bounds it.
    "tests/e2e/core/windows_update/test_crash_cells.py": 7200.0,
    "tests/e2e/core/windows_update/test_crash_cells_mid_git.py": 7200.0,
    # rc.11 run 47096746988, job 144222668228: fresh_install_update was SIGKILL'd at
    # the 3600 s flat cap mid-fixture with zero tests done — it passed in 2640.8 s on
    # rc.10, but on the loaded release runner its fixture (a full install at up to
    # ~1900 s, plus gateway-phase updates behind the job-wide lock) outgrew 3600 s.
    # 5400 s is the 3600 s kill point plus 50% headroom; rc.12 confirmed the bound
    # (passed in 2520.6 s).
    "tests/e2e/core/windows_update/test_fresh_install_update.py": 5400.0,
    # rc.12 run 47161995973, job 144452235577 (install-update, 13 files, -j 6, flat
    # cap 3600 s): 31 tests passed, 0 failed — the three killed files below died at
    # their caps with no assertion failure, and two siblings passed with almost no
    # margin. Per-file times: damaged_checkout 5403.7 s (killed at its 5400 s cap
    # with all 3 tests PASSED, teardown unfinished), interpreter 5083.5 s passed,
    # pause_durable 3601.3 s killed mid-fixture, git_and_holders 3600.9 s killed
    # mid-fixture, gateway_across_update 3550.2 s passed (50 s margin),
    # update_lock_tree 3222.2 s passed (378 s margin). The suite's healthy makespan
    # was 6772 s of the 150-min job, so these caps fit without splitting the job
    # again: the killed files' remaining work is the tail of a fixture (damaged:
    # teardown only), and the longest-first order starts them early.
    # damaged_checkout: two full installs (install + reinstall) plus teardown of
    # the machine; 7200 s is the same bound as interpreter and the crash cells.
    "tests/e2e/core/windows_update/test_damaged_checkout.py": 7200.0,
    # git_and_holders: killed at 3600 s mid-fixture, zero tests done (install +
    # update behind the lock + holder spawn/list); 5400 s is the kill point plus
    # 50% headroom, the rc.11 formula.
    "tests/e2e/core/windows_update/test_git_and_holders.py": 5400.0,
    # pause_durable: killed at 3600 s mid-fixture; one install plus three cells
    # (killed updater, successful update, torn pull) inside a single
    # gateway-phase hold. Worst case install ~2500 s + cells ~3x900 s + teardown
    # ~300 s is ~5500 s; 7200 s headroom, the same bound as the three-cell crash
    # files.
    "tests/e2e/core/windows_update/test_pause_durable.py": 7200.0,
    # gateway_across_update: CI 49324278092 hit the old 5400 s cap mid-first-update (install 1958 s + gateway-phase lock queue; a sibling waited 2948 s), no assertion failure. Same worst case as siblings (install ~1900 + lock cap 3600 + updates/teardown ~700), so 7200 s.
    "tests/e2e/core/windows_update/test_gateway_across_update.py": 7200.0,
    # pause_custody: CI 49617712646 SIGKILL'd it at the 3600 s flat cap (six
    # cells, a real install plus a real gateway restart per cell, no assertion
    # failure; 35 sibling tests passed). It never entered this table, so it
    # kept the flat cap its sibling pause_durable outgrew at rc.12. Same worst
    # case (install ~1900 s + gateway-phase lock queue + cells/teardown), so
    # 7200 s, the pause_durable bound.
    "tests/e2e/core/windows_update/test_pause_custody.py": 7200.0,
    # update_spares_other_installs: two real installs plus an update behind
    # the job-wide lock; passed CI 49617712646 but carries the same flat-cap
    # risk its siblings hit at rc.10-rc.13 and again in that run. Same worst
    # case, so 7200 s before it becomes the next killed file.
    "tests/e2e/core/windows_update/test_update_spares_other_installs.py": 7200.0,
    # upgrade_over_old_gateway: eleven tests over an old-release install plus
    # update behind the job-wide lock; passed CI 49617712646 on the flat cap
    # with the same worst case as its siblings, so 7200 s.
    "tests/e2e/core/windows_update/test_upgrade_over_old_gateway.py": 7200.0,
    # update_lock_tree: passed at 3222.2 s, 378 s margin; runtimes swung by
    # thousands of seconds between rc.10/rc.11/rc.12 (damaged_checkout 2330 s
    # then 5403 s), so a 10% margin is not a bound. rc.13 run 47231143019
    # passed in 3258.7 s but its (a) update waited 1069.9 s on the job-wide
    # gateway-phase lock: worst case install ~1900 s + lock cap 3600 s +
    # updates/teardown ~700 s is ~6200 s, so 7200 s, the interpreter bound.
    "tests/e2e/core/windows_update/test_update_lock_tree.py": 7200.0,
    # rc.13 run 47231143019: test_paths_and_acls.py was SIGKILL'd at the 3600 s
    # flat cap with zero tests done — its fixture (one full install at up to
    # ~1900 s on the loaded release runner, plus the job-wide gateway-phase
    # lock wait) outgrew the cap before any test ran, so teardown never ran
    # either and the non-ASCII profile dir plus serve.git were left behind.
    # Same worst case as the interpreter file (install ~1900 s + lock cap
    # 3600 s + update ~650 s + turn/checks/teardown ~500 s ≈ 6650 s); 7200 s.
    "tests/e2e/core/windows_update/test_paths_and_acls.py": 7200.0,
    # rc.10 run 46863234956: test_interpreter.py was SIGKILL'd at 3603 s without
    # ever reaching its update step — its install took 1700 s, then the update
    # waited on the job-wide gateway-phase lock until the cap fired. rc.11 proved
    # the wait is queue delay, not a hang (it waited the full cap again while a
    # sibling held the lock), so the lock cap is now 3600 s: worst case install
    # 1700 s + lock cap 3600 s + update ~650 s + gateway/turn ~100 s ≈ 6050 s;
    # 7200 s headroom.
    "tests/e2e/core/windows_update/test_interpreter.py": 7200.0,
    # rc.14: the four ACP editor files each boot a real gateway daemon +
    # editor per test (2-3 tests/file) and run 325-522 s healthy on a
    # loaded 1.5-CPU runner — past the 300 s flat cap, so every local run
    # SIGKILL'd them at 300.6 s with zero tests run, and rc.13 shard 3/3
    # failed their tests. Measured green with a 1200 s cap: clarify 325.0 s,
    # mcp_held 325.8 s, wire 344.7 s, sessions 521.8 s. 900 s is ~2.7x the
    # 325-345 s files; sessions gets 1200 s (~2.3x 522 s) because it nearly
    # breaches even the 600 s CI cap.
    "tests/acp_adapter/test_gateway_editor_clarify.py": 900.0,
    "tests/acp_adapter/test_gateway_editor_mcp_held.py": 900.0,
    "tests/acp_adapter/test_gateway_editor_wire.py": 900.0,
    "tests/acp_adapter/test_gateway_sessions.py": 1200.0,
    # rc.14: session_hosted_daemon (3 tests, 342.0 s healthy) and
    # local_automation (5 tests, 382.8 s healthy) both exceed the 300 s flat
    # cap — SIGKILL'd with zero tests run locally (B2/B6/re-run), and rc.13
    # shard 2/3 lists session_hosted_daemon among its never-ran files and
    # local_automation [gui] as failed. Measured green with a 1200 s cap;
    # 900 s is ~2.4x the measured runtimes.
    "tests/gateway/test_session_hosted_daemon.py": 900.0,
    "tests/gateway/test_local_automation.py": 900.0,
    # rc.15 run 47485016451, shard 1/3 (job 145564720112): the duration cache
    # was empty (every shard estimated exactly 2683 x 2.0 s defaults), so the
    # 3x scaler was inert and these ten healthy files were SIGKILL'd at the
    # 600 s flat cap while progressing (dots captured mid-file, zero test
    # failures). Each value is the CI partial run rate (tests done at the
    # kill, linearly extrapolated — per-test cost is dominated by the
    # fresh-Python spawn under load, so the rate is near-linear) plus ~1.3x
    # headroom, floored by the local full-file duration (loaded 1.5-CPU VM,
    # -j 2, measured while a sibling worker ran concurrently).
    # auxiliary_error_policy: 101/134 tests in 601.9 s -> ~800 s; local 120.0 s.
    "tests/agent/test_auxiliary_error_policy.py": 1200.0,
    # compression_rotation_state: 25/40 tests in 601.1 s -> ~960 s; local 122.1 s.
    "tests/agent/test_compression_rotation_state.py": 1200.0,
    # run_agent: 42/276 tests in 602.3 s -> ~3950 s; local 802.7 s.
    "tests/agent/test_run_agent.py": 5400.0,
    # hosted_group_members: all 7 tests done at the kill (x...... [100%]) but
    # the process never exited inside the cap — the tests finished, the tail
    # (teardown/finalization) did not; local 51.1 s.
    "tests/gateway/test_hosted_group_members.py": 900.0,
    # session_mutation_compress_managed: 2 managed-worker compress turns,
    # local 631.8 s for the file (already past the flat cap on a quiet box);
    # CI killed it mid-[False] after [True] failed on a 60s terminal wait
    # ([True] is quarantined rc.16 separately).
    "tests/gateway/test_session_mutation_compress_managed.py": 1800.0,
    # session_tui_ops: 8/12 tests in 602.2 s -> ~900 s; local 310.1 s.
    "tests/gateway/test_session_tui_ops.py": 1200.0,
    # stream_consumer_long_secret_holdback: 3/8 tests in 600.3 s -> ~1600 s;
    # local 170.2 s.
    "tests/gateway/test_stream_consumer_long_secret_holdback.py": 2400.0,
    # icon_flavors: 2/12 tests in 604.7 s -> ~3600 s; each build runs
    # generate-icons.mjs with a 180 s subprocess timeout, and the
    # module-scoped fixture provisions a fresh PM runtime first. Locally
    # unverifiable (fixture download fails on this VM's proxy SSL error).
    "tests/scripts/test_icon_flavors.py": 3600.0,
    # gateway_tickets: 33/56 tests in 600.6 s -> ~1020 s; local 262.6 s.
    "tests/thor_cli/test_gateway_tickets.py": 1500.0,
    # approval_scan_fallback_coverage: 20/33 tests in 600.2 s -> ~990 s;
    # local 186.2 s.
    "tests/tools/test_approval_scan_fallback_coverage.py": 1500.0,
    # rc.17g run 47609370988, shard 1/3: SIGKILL'd at its 813 s scaler
    # bound (3x the 271 s cached duration) with 40/52 tests done, 0
    # failed -- per-test cost ~20.3 s, remaining 12 tests ~244 s, so
    # ~1057 s expected; local 106 s idle / 204 s under 3 hogs.
    # max(1057, 204) x 1.3 = 1374 -> 1500.
    "tests/thor_cli/test_plugin_validate.py": 1500.0,
    # rc.17g run 47609370988, shard 1/3: SIGKILL'd at its 831 s scaler
    # bound (3x the 277 s cached duration) with 15/16 tests done, 0
    # failed -- per-test cost ~55.4 s, remaining 1 test ~55 s, so ~886 s
    # expected. Local VALID duration (uv on PATH) 1139 s -- download
    # dominated (~76 MB per test, fresh HOME/cache each, slow Dell link);
    # max(886, 1139) x 1.3 = 1481 -> 1500 (1200 would leave only 61 s
    # headroom over the measured local duration).
    "tests/pm/test_pip_check.py": 1500.0,
    # rc.17g run 47609370988, shard 1/3: SIGKILL'd at its 936 s scaler
    # bound (3x the 312 s cached duration) with 8/9 tests done (4 pass,
    # 1 fail, 3 pass) -- per-test cost ~117 s, remaining 1 test ~117 s,
    # so ~1053 s expected; local 326 s idle / 373 s under 3 hogs.
    # max(1053, 373) x 1.3 = 1369 -> 1500. (The one F is quarantined
    # rc.17g.)
    "tests/gateway/test_multiplex_hot_serve_live.py": 1500.0,
    # rc.17g run 47609370988, shard 1/3: SIGKILL'd at its 895 s scaler
    # bound (3x the 298 s cached duration) with 14/16 tests done (12
    # pass, 2 skipped) -- per-test cost ~63.9 s, remaining 2 tests
    # ~128 s, so ~1023 s expected; local 134 s idle / 177 s under
    # 3 hogs. max(1023, 177) x 1.3 = 1330 -> 1500.
    "tests/thor_cli/test_update_finish.py": 1500.0,
    # rc.17g run 47609370988, shard 1/3: SIGKILL'd at its 985 s scaler
    # bound (3x the 328 s cached duration) with only 8/22 tests done, 0
    # failed -- per-test cost ~123 s, remaining 14 tests ~1723 s, so
    # ~2708 s expected; local 228 s idle / 432 s under 3 hogs.
    # max(2708, 432) x 1.3 = 3520 -> 3600.
    "tests/tools/test_approval_scan_incomplete_human_only.py": 3600.0,
    # rc.17g run 47609370988, shard 2/3: SIGKILL'd at the 600 s flat cap
    # (no cache entry) with 2/3 tests done, 0 failed -- per-test cost
    # ~300 s, remaining 1 test ~300 s, so ~900 s expected; local 316 s
    # idle / 343 s under 3 hogs. max(900, 343) x 1.3 = 1170 -> 1200.
    "tests/gateway/test_session_mutation_compress.py": 1200.0,
    # rc.17g run 47609370988, shard 3/3: SIGKILL'd at the 600 s flat cap
    # (no cache entry) with 6/7 tests done (2 pass, 3 fail, 1 pass) --
    # per-test cost ~100 s, remaining 1 test ~100 s, so ~700 s expected;
    # local 248 s idle / 293 s under 3 hogs. max(700, 293) x 1.3 = 910
    # -> 1200 (next ladder rung). (The three Fs are quarantined rc.17g.)
    "tests/gateway/test_managed_worker_launch.py": 1200.0,
    # rc.17h run 47624288033, shard 3/3: SIGKILL'd at its 1144 s scaler
    # bound (3x the 381 s cached duration) with 19/128 tests done, 0
    # failed -- per-test cost ~60.6 s (fresh-Python spawn + gateway rig
    # with SQLite DDL fsyncs per leg, dilating ~8.8x vs local under shard
    # load), remaining 109 tests ~6605 s, so ~7755 s expected; local
    # 885.3 s idle (-j 1, uv on PATH). max(7755, 885) x 1.3 = 10081 ->
    # 10800. NOTE: at the observed CI rate the file alone exceeds the
    # 120-min job timeout, so this bound only helps on a less-loaded run;
    # if it passes, the cache learns the real duration and the scaler
    # takes over from the override.
    "tests/gateway/test_child_notice_profile_admission.py": 10800.0,
    # rc.17h run 47624288033, shard 3/3: SIGKILL'd at the 600 s flat cap
    # (no cache entry) with all 6 tests done (.xx.xx [100%], 2 pass +
    # 4 xfail) -- the tests finished, the teardown/finalization tail did
    # not exit inside the cap; local 192.8 s. max(602, 193) x 1.3 = 783
    # -> 900 (rc.15 hosted_group_members precedent: same shape, 900).
    "tests/gateway/test_managed_worker_images.py": 900.0,
    # rc.17h run 47624288033, shard 2/3: SIGKILL'd at the 600 s flat cap
    # (no cache entry) with 4/5 tests done (1 fail + 3 pass) -- per-test
    # cost ~150 s, remaining 1 test ~150 s, so ~751 s expected; local
    # 184.8 s, 5/5 pass (the CI F does not reproduce locally -- load
    # artifact). max(751, 185) x 1.3 = 977 -> 1200.
    "tests/acp_adapter/test_gateway_editor_mcp.py": 1200.0,
    # rc.17h run 47624288033, shard 2/3: SIGKILL'd at the 600 s flat cap
    # (no cache entry) with 8/20 tests done, 0 failed -- per-test cost
    # ~75.5 s, remaining 12 tests ~906 s, so ~1510 s expected; local
    # 220.9 s. max(1510, 221) x 1.3 = 1963 -> 2400.
    "tests/gateway/test_pre_command_in_gateway.py": 2400.0,
    # rc.17h run 47624288033, shard 2/3: SIGKILL'd at the 600 s flat cap
    # (no cache entry) with 19/36 tests done [52%], 0 failed -- per-test
    # cost ~31.6 s, remaining 17 tests ~538 s, so ~1138 s expected;
    # local 130.1 s. max(1138, 130) x 1.3 = 1480 -> 1500.
    "tests/thor_cli/test_web_server_messaging_profiles.py": 1500.0,
    # rc.17i run 47634730094, shard 2/3: SIGKILL'd at the 600 s flat cap
    # (no cache entry) with 5/8 tests done (.xxx., 2 pass + 3 xfail) --
    # per-test cost ~120 s, remaining 3 tests ~360 s, so ~961 s expected
    # for one attempt; local 211.7 s (5v 3xp). The last completed CI
    # attempts took 545.7-569.2 s and the retry-summed wall was 1130.9 s
    # (run 47624288033, FLAKY on [rate_limit]). The entry was missing
    # because the FLAKY run wrote no duration and shard 2 never won the
    # most-recent cache restore (see tests.yml). max(1130.9, 211.7) x 1.3
    # = 1470 -> 1500; the per-attempt route agrees (max(961, 212) x 1.3
    # = 1249 -> 1500, next rung up).
    "tests/gateway/test_session_kanban.py": 1500.0,
    # rc.17j run 47642827246, shard 2/3: SIGKILL'd at the 600 s flat cap
    # (no override; cached 138.7 s -> bound max(600, 3x138.7=416) = 600)
    # with 516/637 tests done (1 F at position 17, unnamed) -- per-test
    # cost ~1.17 s, remaining 121 tests ~142 s, so ~746 s expected for
    # one attempt; local 1007.1 s (637 pass, 0 failed). max(746, 1007)
    # x 1.3 = 1309 -> 1500. The local run confirms the cap bites: the
    # first local attempt died at the 300 s default cap (cached 7.9 s
    # from a 1-test run). After one clean pass the cache learns ~746 s
    # and the 3x scaler (~2238 s) takes over.
    "tests/tui_gateway/test_tui_gateway_server.py": 1500.0,
    # rc.17k run 47654557959, shard 2/3: SIGKILL'd at the 600 s flat cap
    # (no override; no cache entry -- the 526.0 s clean pass from rc.17i
    # run 47642827246 shard 2/3 never entered a restored cache: shard 1
    # won the restore and shard 2's clean entries were discarded, so the
    # bound was max(600, 3xNone) = 600) with 5/26 tests done, 0 failed --
    # per-test cost ~120.1 s, so ~3122 s by the uniform per-test
    # extrapolation. That overstates it: the file's work is 200 _settle
    # calls concentrated in the first 8 items (the last 18 params do no
    # settles), and the 5 dots already cover 142 settles -- ~4.23 s/settle
    # on the loaded shard, so ~850 s for the whole file; the rc.17i clean
    # pass took 526.0 s (26v). Locally the first attempt died at the 300 s
    # default cap with 4/26 done (108 settles, ~2.78 s/settle) -> ~556 s
    # expected. max(850, 556) x 1.3 = 1105 -> 1200 by the formula, rounded
    # up one rung to 1500: the rc.17i->rc.17j rate swung 1.6x, and at
    # 1.6x the rc.17j rate the file needs ~1400 s. After one clean pass
    # the cache learns the real duration and the 3x scaler takes over.
    "tests/tui_gateway/test_hosted_room_discussion_limits.py": 1500.0,
}

# One-shot retry of failing test FILES. A file that exits non-zero is re-run
# once in a fresh subprocess; if the re-run passes, the file counts as passed
# but is loudly reported as FLAKY so it gets fixed rather than hidden.
# Deterministic failures fail both attempts — a real regression can never be
# laundered into green by this (it would have to flake in our favor twice in
# a row on the same runner, which is exactly the definition of a flake).
# Set to 0 to disable (env: THOR_TEST_FILE_RETRIES).
_DEFAULT_FILE_RETRIES = 1

# Duration cache: maps relative file paths to last-observed subprocess
# wall-clock seconds. Used by ``--slice`` to distribute files across
# CI jobs by estimated total time, so no one job gets all the slow files.
_DURATIONS_FILE = "test_durations.json"


def _split_pathspec(value: str) -> list[str]:
    """Split a separator-joined path list (``--paths``/``--files``/
    ``THOR_TEST_PATHS``) into individual paths.

    POSIX: ``:``-separated, as documented.

    Windows: ``;`` (``os.pathsep``) and ``:`` are both accepted as
    separators, but a ``:`` that forms a drive letter (``C:\\...`` or
    ``C:/...``) stays glued to its path — a naive ``split(":")`` turns
    ``C:\\repo\\tests`` into ``['C', '\\repo\\tests']``, where the bogus
    ``C`` becomes a phantom discovery root and the rooted remainder only
    resolves by accident of ``Path.__truediv__`` re-anchoring it onto
    ``repo_root``'s drive.
    """
    if sys.platform != "win32":
        return [p for p in value.split(":") if p.strip()]
    parts: list[str] = []
    for chunk in value.split(";"):
        raw = chunk.split(":")
        i = 0
        while i < len(raw):
            part = raw[i]
            if (
                len(part) == 1
                and part.isalpha()
                and i + 1 < len(raw)
                and raw[i + 1][:1] in ("\\", "/")
            ):
                part = f"{part}:{raw[i + 1]}"
                i += 1
            parts.append(part)
            i += 1
    return [p for p in parts if p.strip()]

# Host-OS gating (see the ``_OS_MARKS`` block in tests/conftest.py): tests
# marked for another host are collected and SKIPPED by the conftest hook —
# this runner never executes them, by construction. The summary calls that
# out explicitly so a local run isn't misread as covering macOS/Windows
# behaviour, and names the CI lane where those tests actually execute.


def _apply_pytest_ignores(
    files: list[Path], pytest_args: list[str], repo_root: Path
) -> list[Path]:
    """Drop the files a passthrough ``--ignore``/``--ignore-glob`` names.

    Each file is handed to its own pytest as an explicit argument, and pytest
    applies ``--ignore``/``--ignore-glob`` only while recursing directories,
    never to an explicit file argument. Forwarded as-is, the flags are no-ops:
    the CI lane's ``--ignore-glob='*test_desktop_update_windows_*.py'`` gate
    ran every one of those files on PRs it was meant to spare. Apply them here
    with pytest's own matching (``fnmatch`` on the absolute path, relative
    patterns anchored at the invocation directory, the repo root here).
    """
    paths: list[Path] = []
    globs: list[str] = []
    i = 0
    while i < len(pytest_args):
        tok = pytest_args[i]
        flag, eq, value = tok.partition("=")
        if flag in ("--ignore", "--ignore-glob"):
            if not eq:
                i += 1
                value = pytest_args[i] if i < len(pytest_args) else ""
            if value:
                anchored = Path(value) if Path(value).is_absolute() else repo_root / value
                if flag == "--ignore":
                    paths.append(anchored.resolve())
                else:
                    globs.append(str(anchored))
        i += 1
    if not paths and not globs:
        return files

    def _ignored(file: Path) -> bool:
        real = file.resolve()
        if any(real == p or p in real.parents for p in paths):
            return True
        return any(fnmatch.fnmatch(str(file), g) or fnmatch.fnmatch(str(real), g) for g in globs)

    kept = [f for f in files if not _ignored(f)]
    ignored = len(files) - len(kept)
    if ignored:
        print(f"note: --ignore/--ignore-glob excluded {ignored} test "
              f"file{'s' if ignored != 1 else ''} from this run.", flush=True)
    return kept


def _select_files(
    args: argparse.Namespace, pytest_passthrough: list[str], repo_root: Path
) -> tuple[list[Path], list[Path]]:
    """Return ``(files, discovery roots)`` for this run, passthrough ignores applied."""
    # --files / --files-from: explicit file list (argv or file-backed) from
    # the CI generate job — skip discovery.
    if args.files and args.files_from:
        print(
            "error: --files and --files-from are mutually exclusive", file=sys.stderr
        )
        sys.exit(2)
    named = args.paths_positional or args.files or args.files_from or args.paths != ":".join(_DEFAULT_ROOTS)
    if args.require_paths and not named:
        print("error: name a test path (scripts/run_tests.sh with no path runs the full suite)",
              file=sys.stderr)
        sys.exit(2)
    roots: list[Path] = []
    if args.files:
        files = [repo_root / f for f in _split_pathspec(args.files)]
    elif args.files_from:
        files = [repo_root / f for f in _read_files_from(args.files_from)]
    else:
        # Resolve discovery roots: positional path args override --paths if any
        # were supplied, otherwise --paths (which itself defaults to 'tests').
        if args.paths_positional:
            roots = [repo_root / p for p in args.paths_positional]
            # Discovery skips a root that does not exist, which is right for
            # the --paths defaults but turns a mistyped or deleted file the
            # caller NAMED into a green run that never tested it.
            missing = [p for p, root in zip(args.paths_positional, roots) if not root.exists()]
            if missing:
                print(f"error: no such test path: {' '.join(missing)}", file=sys.stderr)
                sys.exit(2)
        else:
            roots = [repo_root / p for p in _split_pathspec(args.paths)]

        if args.include_integration:
            # Caller takes responsibility — typically used via explicit -k filter.
            global _SKIP_PARTS
            _SKIP_PARTS = set()

        files = _discover_files(roots)
    return _apply_pytest_ignores(files, pytest_passthrough, repo_root), roots


def _read_files_from(spec: str) -> list[str]:
    """Read an explicit test-file list from *spec* - a path, or ``-`` for stdin.

    One path per line, blank lines ignored. This is the file-backed
    counterpart of ``--files`` for lists that exceed the kernel's
    per-argument cap (``MAX_ARG_STRLEN``, 128 KiB on Linux): the
    whole-suite list is already ~210 KB, so passing it as one ``--files``
    argv element dies with ``E2BIG`` in ``execve`` before the runner's
    first line can even run.
    """
    if spec == "-":
        text = sys.stdin.read()
    else:
        try:
            text = Path(spec).read_text(encoding="utf-8-sig")
        except OSError as exc:
            print(f"error: --files-from: cannot read {spec!r}: {exc}", file=sys.stderr)
            sys.exit(2)
    return [line.strip() for line in text.splitlines() if line.strip()]


# Lane names keyed the way platforms() specs resolve (scripts/ci/list_os_marked_tests.py
# shares the resolver with the CI selector so the note and the lanes never disagree).
_HOST_LANE = {"linux": "linux", "darwin": "macos", "win32": "windows"}
_LANES = {
    "linux": "the main Linux CI lane",
    "macos": "the macOS Python-tests lane",
    "windows": "the Windows Python-tests lane",
}


def _off_host_marker_files(files: list[Path]) -> dict[str, int]:
    """Count discovered files carrying a platforms() spec that excludes this host.

    Text-level scan, same resolver as scripts/ci/list_os_marked_tests.py:
    over-counting a prose mention is harmless here (the note is informational);
    what matters is never reporting 0 while gated tests exist.
    """
    host = _HOST_LANE.get(sys.platform, sys.platform)
    counts: dict[str, int] = {}
    for path in files:
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        for spec in gated_specs(text):
            hosts = spec_hosts(spec)
            if hosts and host not in hosts:
                counts[spec] = counts.get(spec, 0) + 1
    return counts


def _approximately_count_tests(
    files: list[Path], repo_root: Path
) -> dict[Path, int]:
    """
    Make a decent estimate at individual tests per file.
    Running ``pytest --co -q`` is WAY too slow because it actually imports everything.

    Returns a mapping ``{file_path: test_count}``. Files with zero
    collected tests are omitted from the dict (not an error — e.g. the
    file only defines fixtures / conftest helpers).

    """

    results = {}

    for path in files:
        with open(path, "r", encoding="utf-8-sig") as f:
            contents = f.read()
        results[path] = contents.count("def test_")

    return results


def _discover_files(roots: list[Path]) -> list[Path]:
    """Return every ``test_*.py`` under the given roots (sorted).

    Roots may be directories (recursed for ``test_*.py``) or explicit
    ``.py`` files (included as-is, even if they don't match the
    ``test_*`` prefix — caller knows what they want).

    Exclude any file whose path contains a component in ``_SKIP_PARTS``,
    UNLESS the user explicitly named it as a root (in which case the
    user's intent overrides the skip filter). This makes
    ``scripts/run_tests.sh tests/docker/`` work locally the same way
    ``pytest tests/docker/`` does — the CI-level skip exists to keep
    the sharded matrix from blowing up, not to block targeted runs.
    """
    seen: set[Path] = set()
    out: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        if root.is_file():
            # Explicit file: include it as-is, skip the _SKIP_PARTS filter
            # since the user named it directly.
            real = root.resolve()
            if real not in seen:
                seen.add(real)
                out.append(root)
            continue
        # If the explicit root itself sits inside a skipped dir (e.g.
        # the user said ``tests/docker``), the user has overridden the
        # skip for that subtree. Compute the set of skip-parts the user
        # opted into, and only filter files whose path crosses a
        # skip-part *outside* that opt-in.
        root_skip_overrides = {
            part for part in root.parts if part in _SKIP_PARTS
        }
        effective_skips = _SKIP_PARTS - root_skip_overrides
        for path in root.rglob("test_*.py"):
            if any(part in effective_skips for part in path.parts):
                continue
            real = path.resolve()
            if real in seen:
                continue
            seen.add(real)
            out.append(path)
    return sorted(out)


def _kill_tree(proc: subprocess.Popen, pgid: int | None = None) -> None:
    """Kill the pytest subprocess and every descendant it spawned.

    A test run can spin up uvicorn servers, async runtimes, or other
    long-running grandchildren that survive the pytest subprocess exit
    if we don't kill the whole tree. ``subprocess.Popen.kill()`` only
    targets the immediate child; grandchildren reparent to PID 1
    (Linux) / get adopted by services.exe (Windows) and leak.

    POSIX: the caller must pass ``pgid`` — the process group id captured
    immediately after Popen (via ``os.getpgid(proc.pid)``). We can't
    look it up here in the happy path because by the time we get
    called the leader process has already been reaped and its pid is
    gone from the kernel's process table, even though descendants in
    the group are still alive. SIGKILL'ing the captured pgid takes out
    everything in that group atomically.

    Windows: ``taskkill /F /T /PID`` walks the recorded ppid chain and
    terminates the whole tree, even when the root has already exited.

    Why not psutil: psutil walks the parent-child tree, but in the
    happy path the root has already been reaped so ``psutil.Process(pid)``
    can't find it; grandchildren reparented to PID 1 are also
    unreachable by tree walk at that point. The platform-native
    primitives (process groups / taskkill) handle both cases correctly
    without an extra abstraction layer.
    """
    if proc.pid is None:
        return

    if sys.platform == "win32":
        try:
            
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )  # windows-footgun: ok
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            pass
    else:
        # POSIX: kill the captured pgid. Local-import signal so the
        # SIGKILL attribute is never referenced on Windows.
        if pgid is not None:
            try:
                import signal as _signal
                os.killpg(pgid, _signal.SIGKILL)  # windows-footgun: ok
            except (ProcessLookupError, PermissionError, OSError):
                pass

    # Belt-and-suspenders: ensure subprocess.communicate() sees the exit.
    try:
        proc.kill()
    except (ProcessLookupError, OSError):
        pass


def _kill_detached_leftovers(temproot: str) -> None:
    """SIGKILL every process whose environment still points into this attempt's temp root.

    ``_kill_tree`` reaches the attempt's process group only. A detached child
    (``start_new_session=True``: an auto-started ``gateway run``, a ``setsid``
    server) leaves that group, is reparented to init when its parent exits, and
    used to run forever: 215 orphan gateways (~52 GB RSS) piled up on one host.
    Every descendant carries the attempt's unique temproot in its environment
    (``PYTEST_DEBUG_TEMPROOT``/``TMPDIR``, or a ``HOME``/``THOR_HOME`` a fixture
    made under it), so it names exactly this attempt's processes and nothing else.
    Linux-only (``/proc``); elsewhere the process-group kill is all there is.
    """
    if not os.path.isdir("/proc"):
        return
    import signal as _signal

    root = os.fsencode(temproot)
    for entry in os.listdir("/proc"):
        if not entry.isdigit() or int(entry) == os.getpid():
            continue
        try:
            with open(f"/proc/{entry}/environ", "rb") as fh:
                values = [item.partition(b"=")[2] for item in fh.read().split(b"\0")]
            if not any(v == root or v.startswith(root + b"/") for v in values):
                continue
            os.kill(int(entry), _signal.SIGKILL)  # windows-footgun: ok — /proc exists only on Linux
        except OSError:
            continue


def _effective_file_timeout(
    file: Path,
    repo_root: Path,
    file_timeout: float,
    durations: dict[str, float] | None,
) -> float:
    """Scale the per-file timeout for files whose last observed runtime
    approaches the flat cap.

    The flat ``file_timeout`` (default 300s) is sized for the typical file,
    but a handful of large-collection files (e.g. ``tests/test_thor_state.py``,
    239 tests × subprocess-per-test overhead) legitimately run 200s+ on a
    quiet runner. Under CI load that dilates past the cap, the file is
    SIGKILL'd mid-run, and the automatic retry then passes — a manufactured
    FLAKY report for a file that was never broken (seen 2026-08-18 on main:
    first attempt killed at 300s, retry passed in 205s).

    Rule: a file gets ``max(flat_cap, 3 × last_observed_duration)``. Files
    without a cache entry keep the flat cap. This only ever *raises* the
    bound — a genuinely hung file is still killed, just with headroom
    proportional to its known-good runtime.

    On top of that, ``_FILE_TIMEOUT_OVERRIDES`` raises the bound for the
    handful of files whose healthy runtime exceeds the flat cap but which
    can never earn a cache entry (see the table: the scaler only learns
    from first-attempt passes, and the Windows lane never restores the
    cache). Keys are compared POSIX-normalized: ``_format_file`` renders
    backslashes on Windows while cache keys written on Linux use forward
    slashes, so a raw lookup would miss every cross-platform entry.
    """
    key = _format_file(file, repo_root).replace("\\", "/")
    override = _FILE_TIMEOUT_OVERRIDES.get(key)
    if override is not None:
        file_timeout = max(file_timeout, float(override))
    if not durations:
        return file_timeout
    cached = durations.get(key)
    if cached is None:
        cached = durations.get(_format_file(file, repo_root))
    if not cached:
        return file_timeout
    return max(file_timeout, float(cached) * 3.0)


def _clean_pass_durations(
    file_times: list[tuple[Path, float]],
    failures: list[tuple[Path, str, dict[str, int]]],
    flaky: list[tuple[Path, str]],
) -> list[tuple[Path, float]]:
    """Keep only durations from files that passed on their first attempt.

    ``file_times`` records every file's total subprocess wall, including a
    timed-out attempt (~the cap) and retry-summed walls for FLAKY files.
    Feeding those into the cache would let the timeout scaler compound: a
    file that hung once is cached at ~300s, gets a 900s bound next run,
    hangs again and is cached at ~900s, and so on until the job timeout
    is the only bound left. A duration is a measurement of a healthy run
    or it is not a measurement; failed and retried files keep their last
    known-good entry instead.
    """
    excluded = {f for f, _o, _s in failures} | {f for f, _o in flaky}
    return [(f, t) for f, t in file_times if f not in excluded]


def _run_one_file(
    file: Path,
    pytest_args: list[str],
    repo_root: Path,
    file_timeout: float,
    retries: int = 0,
) -> tuple[Path, int, str, dict[str, int], float]:
    """Run ``python -m pytest <file> <pytest_args>`` in a fresh subprocess.

    Returns (file, returncode, captured_combined_output, summary_counts, subprocess_wall_seconds).

    ``retries`` > 0 enables the one-shot flake retry: a non-zero exit is
    re-run in a fresh subprocess; if the re-run passes, the file counts as
    passed but the output is prefixed with a FLAKY banner and the file/output
    are recorded in ``_FLAKY_RESULTS`` so the summary can call it out. A
    deterministic failure fails every attempt, so real regressions cannot
    be laundered green.

    ``summary_counts`` is the result of ``_parse_pytest_summary(output)`` —

    pytest exit codes (https://docs.pytest.org/en/stable/reference/exit-codes.html):
        0 = all tests passed
        1 = some tests failed
        2 = test execution interrupted
        3 = internal error
        4 = pytest CLI usage error
        5 = no tests collected

    We treat exit 5 as a pass: it just means every test in the file was
    skipped or filtered by a marker (e.g. ``-m 'not integration'`` skips
    files where every test is marked integration). That's intentional and
    not a failure mode.

    On per-file timeout (``file_timeout`` seconds) or any other exception
    during ``communicate()``, we kill the whole process group / process
    tree so grandchildren (uvicorn servers, async runtimes, etc.) do not
    orphan onto PID 1. This outer timeout exists only to
    bound a pathologically slow or hung file as a whole.
    """
    file, rc, output, summary, subproc_wall = _run_one_file_once(
        file, pytest_args, repo_root, file_timeout
    )
    attempt = 0
    # A worker killed by signal (OOM, SIGKILL) or the file timeout is a runaway, not a flake:
    # relaunching it doubles the damage while the first tree is still being reaped.
    if rc < 0 or rc == 124:
        retries = 0
    while rc != 0 and attempt < retries:
        attempt += 1
        first_output = output
        file, rc, output, summary, subproc_wall2 = _run_one_file_once(
            file, pytest_args, repo_root, file_timeout
        )
        subproc_wall += subproc_wall2
        if rc == 0:
            output = (
                f"⚠ FLAKY: failed on attempt 1, passed on retry "
                f"(attempt {attempt + 1}). Fix the flake — do not ignore this.\n"
                f"--- first-attempt output ---\n{first_output}\n"
                f"--- retry output ---\n{output}"
            )
            with _flaky_lock:
                _FLAKY_RESULTS.append((file, output))
    return file, rc, output, summary, subproc_wall


# Files that failed once and passed on retry, with both attempts' output.
# Keeping the traceback is load-bearing: a self-healed flake without its
# failing assertion is only a filename, which forces another expensive full
# run to rediscover the race.
_FLAKY_RESULTS: list[tuple[Path, str]] = []
_flaky_lock = threading.Lock()


def _run_one_file_once(
    file: Path,
    pytest_args: list[str],
    repo_root: Path,
    file_timeout: float,
) -> tuple[Path, int, str, dict[str, int], float]:
    """Single attempt of a per-file pytest subprocess (see _run_one_file)."""

    # Give this subprocess its own pytest temp root.
    #
    # pytest builds its tmp_path root as <temproot>/pytest-of-<user>/. At the
    # end of a session it walks that directory with cleanup_dead_symlinks().
    # The walk lists the directory. Then it asks whether the `pytest-current`
    # symlink resolves. Then it unlinks the symlink.
    #
    # Every file shared one root. A second process replaced that symlink
    # between the question and the unlink. The first process then died with
    # FileNotFoundError after all of its tests passed.
    #
    # The risk grows with the number of processes that finish together. At 8
    # workers it never occurred. At 144 workers it occurs.
    #
    # One root for each subprocess removes the shared directory that the race
    # needs. The parent deletes the root after the attempt.
    env = os.environ.copy()
    temproot = tempfile.mkdtemp(prefix="r-", dir=_runner_scratch_root())
    env["PYTEST_DEBUG_TEMPROOT"] = temproot
    # Every tempfile.* call inside the test process lands in the same per-run root, so the
    # parent's cleanup of ``temproot`` removes them too instead of leaving them in /tmp.
    env["TMPDIR"] = temproot

    subproc_start = time.monotonic()
    proc, pgid = start_pytest(file, pytest_args, repo_root, env, _runner_scratch_root())

    try:
        output, _ = proc.communicate(timeout=file_timeout)
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        _kill_tree(proc, pgid=pgid)
        try:
            output, _ = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            output = "(file timeout exceeded; output unavailable)"
        rc = 124  # de facto convention for "killed by timeout".
        output = (
            f"({file_timeout:.0f}s exceeded; "
            f"process tree SIGKILL'd)\n{output}"
        )
    except BaseException:
        # KeyboardInterrupt / runner crash — make sure no zombie
        # grandchildren outlive us.
        _kill_tree(proc, pgid=pgid)
        raise
    else:
        # Happy path: pytest exited on its own. Kill the group anyway in
        # case it left grandchildren behind; already-dead is a no-op.
        _kill_tree(proc, pgid=pgid)

        output +=  "\n"
    finally:
        _kill_detached_leftovers(temproot)
        # Delete the temp root for this attempt. Nothing reads it after the
        # subprocess exits. More than 3000 of them fill the disk of the
        # runner over one suite. Permission fixtures leave read-only dirs
        # behind; make them writable and retry instead of skipping them.
        _rmtree_force(temproot)

    if rc not in (0, 5) and not output.strip():
        output = f"pytest child exited {rc} (0x{rc & 0xffffffff:08x}) with no output: {file}\n"
    elif rc > 1 and rc not in (5, 124):
        # A file can pass every test and still exit non-zero; without the
        # status the failure dump shows only a green pytest summary.
        output += f"(pytest child exit status {rc})\n"

    if rc == 5:
        # No tests collected in THIS file — legitimate per-file: a
        # platform-gated or fully-marker-filtered file (e.g. a win32-only
        # suite on Linux) collects nothing and must not fail the suite.
        # Tolerated here; the RUN-level guard in main() still fails when
        # NOTHING was collected across every file, so a broken invocation
        # (venv without pytest, -k that matches nothing) can't report green.
        rc = 0
    summary = _parse_pytest_summary(output)
    if rc != 0 and _COLLECTION_ERROR_RE.search(output):
        summary["collect_error"] = 1
    crash = _describe_interpreter_crash(rc, output) if rc != 0 else None
    if crash:
        # Same convention as the timeout path: the diagnosis leads the
        # captured output, so the failure dump reads correctly on its own.
        summary["crashed"] = 1
        output = f"(interpreter crashed: {crash})\n{output}"
    subproc_wall = time.monotonic() - subproc_start
    return file, rc, output, summary, subproc_wall


def _parse_pytest_summary(output: str) -> dict[str, int]:
    """Extract per-file test pass/fail/skip counts from pytest output.

    pytest prints a summary line like ``12 passed, 3 skipped, 1 failed in 2.1s``
    as the last non-empty line before the short test summary.  We scrape that
    line for the individual counts so the progress display can show test-level
    granularity instead of just file-level pass/fail.

    Returns a dict with keys ``passed``, ``failed``, ``skipped``, ``errors``,
    ``xfailed``, ``xpassed`` (only keys found in the output are present).
    """
    result: dict[str, int] = {}
    # Walk backwards from the end — the summary line is always near the tail.
    for line in reversed(output.splitlines()):
        line = line.strip()
        if not line:
            continue
        # Match "N passed", "N failed", "N skipped", "N errors", "N xfailed", "N xpassed"
        for m in re.finditer(r"(\d+)\s+(passed|failed|skipped|errors|xfailed|xpassed)", line):
            result[m.group(2)] = int(m.group(1))
        # Also match "N error" (singular — pytest uses this sometimes).
        for m in re.finditer(r"(\d+)\s+error\b", line):
            result.setdefault("errors", result.get("errors", 0) + int(m.group(1)))
        if result:
            # Found the counts line — done.
            break
        # Stop at the short test summary header (if any) — everything above
        # that is individual failure details, not the counts line.
        if line.startswith("FAILED") or line.startswith("SHORT TEST SUMMARY"):
            break
    return result


def _describe_interpreter_crash(rc: int, output: str) -> Optional[str]:
    """Return a one-line description when the pytest subprocess died instead of exiting.

    A native fault (sqlite stepping a connection another thread closed,
    #113186) kills the interpreter mid-file: faulthandler prints ``Fatal
    Python error: Segmentation fault`` and the process dies by signal, so
    there is no summary line and every count parses to 0. Without this the
    file is reported as "no tests ran (collection/import error)" under a
    summary that says ``0 failed`` — the wrong diagnosis in both places.
    """
    fatal = next(
        (line.strip() for line in output.splitlines() if "Fatal Python error:" in line),
        None,
    )
    if fatal:
        # The faulthandler banner is appended to the progress dots of the
        # last test; keep only the banner.
        fatal = fatal[fatal.index("Fatal Python error:"):]
    if rc < 0:
        import signal as _signal

        try:
            name = _signal.Signals(-rc).name
        except ValueError:
            name = f"signal {-rc}"
        return f"{fatal} ({name})" if fatal else f"killed by {name}"
    return fatal


def _format_file(file: Path, repo_root: Path) -> str:
    """Render a test-file path for display: strip the repo-root prefix
    when possible so output reads ``tests/acp_adapter/test_auth.py`` instead of
    ``/home/runner/work/thor-agent/thor-agent/tests/acp_adapter/test_auth.py``.

    Falls back to the absolute path for anything outside the repo root.
    """
    try:
        return str(file.resolve().relative_to(repo_root.resolve()))
    except ValueError:
        return str(file)


def _print_progress(
    tests_done: int,
    approx_total_tests: int,
    file: Path,
    rc: int,
    dur: float,
    repo_root: Path,
    tests_passed: int,
    tests_failed: int,
    test_counts: dict[Path, int],
    file_summary: dict[str, int] | None = None,
    subproc_wall: float | None = None,
) -> None:
    """Single-line live progress.

    When ``file_summary`` is provided (parsed from pytest output), the
    per-file parenthetical shows individual test pass/fail counts instead
    of just the total test count.

    ``subproc_wall`` is the actual subprocess wall-clock time (excluding
    queue-wait). When available, the display shows both the subprocess
    time and the queue-inclusive elapsed time.
    """
    status = "✓" if rc == 0 else "✗"
    pct = min((tests_done / approx_total_tests * 100), 100) if approx_total_tests else 0
    # Digit width for left-side counter padding (derived from total file count).
    fw = len(str(tests_passed + tests_failed))
    # Build per-file test count string.
    if file_summary:
        parts = []
        p = file_summary.get("passed", 0)
        f = file_summary.get("failed", 0)
        s = file_summary.get("skipped", 0)
        e = file_summary.get("errors", 0)
        if p:
            parts.append(f"{p}✓")
        if f:
            parts.append(f"{f}✗")
        if s:
            parts.append(f"{s}s")
        if e:
            parts.append(f"{e}e")
        # xfailed/xpassed are rare; include if present.
        xf = file_summary.get("xfailed", 0)
        xp = file_summary.get("xpassed", 0)
        if xf:
            parts.append(f"{xf}xf")
        if xp:
            parts.append(f"{xp}xp")
        if file_summary.get("crashed"):
            parts.append("CRASHED")
        test_str = " ".join(parts) + ", " if parts else ""
    else:
        n_tests = test_counts.get(file, 0)
        test_str = f"{n_tests} tests, " if n_tests else ""
    # Show subprocess time when available; fall back to queue-inclusive dur.
    if subproc_wall is not None:
        time_str = f"{subproc_wall:.1f}s"
    else:
        time_str = f"{dur:.1f}s"
    msg = (
        f"[{pct:5.1f}% | {tests_done:>5}/~{approx_total_tests}"
        f" | ✓{tests_passed:>{fw}} | ✗{tests_failed:>{fw}}] "
        f"{status} {_format_file(file, repo_root)} ({test_str}{time_str})"
    )
    # Truncate to terminal width if available (no clobbering ANSI lines).
    try:
        cols = os.get_terminal_size().columns
        if len(msg) > cols:
            msg = msg[: cols - 1] + "…"
    except OSError:
        pass
    print(msg, flush=True)


def _print_inline_failure(
    file: Path, output: str, repo_root: Path, pytest_passthrough: list[str]
) -> None:
    """Print a compact failure summary immediately when a file fails.

    Shows the tail of the pytest output (the failure section with stack
    traces) and a ready-to-run repro command, so the developer doesn't
    have to wait for the full run to finish before seeing what broke.
    """
    rel = _format_file(file, repo_root)
    # Build a repro command the developer can copy-paste.
    passthrough_str = " ".join(pytest_passthrough) if pytest_passthrough else ""
    repro = f"python -m pytest {rel}"
    if passthrough_str:
        repro += f" {passthrough_str}"

    # Grab just the failure lines (last ~30 lines of pytest output —
    # typically the FAILED summary + short test info).
    lines = output.rstrip().splitlines()
    tail = "\n".join(lines[-30:])

    print(flush=True)
    print(f"  ╔╍ Failed: {rel} ╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍", flush=True)
    for line in tail.splitlines():
        print(f"  ║ {line}", flush=True)
    print("  ║", flush=True)
    print(f"  ║  Repro: {repro}", flush=True)
    print("  ╚╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍╍", flush=True)
    print(flush=True)


def _load_durations(repo_root: Path) -> dict[str, float]:
    """Read the duration cache from the repo root.

    Returns a dict mapping relative file paths (e.g.
    ``tests/tools/test_code_execution.py``) to wall-clock seconds from
    the last run. Missing or corrupt file → empty dict (safe fallback).
    """
    path = repo_root / _DURATIONS_FILE
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError) as exc:
        print(f"[ERROR] Failed to load json durations file! {exc}")
        return {}


def _save_durations(
    file_times: list[tuple[Path, float]],
    repo_root: Path,
) -> None:
    """Write the duration cache so future ``--slice`` runs can use it.

    Merges with any existing cache so entries from files not in the
    current run (e.g. from a different slice) are preserved. Keys are
    repo-relative paths so the cache is portable across checkouts
    and CI runners.
    """
    data: dict[str, float] = _load_durations(repo_root)
    for f, t in file_times:
        key = _format_file(f, repo_root)
        data[key] = round(t, 3)
    path = repo_root / _DURATIONS_FILE
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


#: Estimate for a file with no cached duration (roughly the P50 from profiling).
_DEFAULT_FILE_DURATION = 2.0


def _estimated_duration(file: Path, durations: dict[str, float], repo_root: Path) -> float:
    return float(durations.get(_format_file(file, repo_root), _DEFAULT_FILE_DURATION))


def _compute_lpt_slices(
    files: list[Path],
    slice_count: int,
    durations: dict[str, float],
    repo_root: Path,
) -> list[list[Path]]:
    """Distribute files across N slices using LPT (Longest Processing Time first).

    Sorts files by estimated duration descending, then greedily assigns each
    file to the slice with the smallest accumulated time so far. This
    minimizes the makespan (max slice duration) and keeps CI jobs balanced.

    Files with no cached duration get _DEFAULT_FILE_DURATION. This means first-time runs (no cache) still
    get reasonable distribution, and new files don't all land in one slice.

    Returns a list of N file-lists, one per slice (0-indexed).
    """
    if slice_count < 2:
        return [files]

    file_durs: list[tuple[Path, float]] = []
    for f in files:
        dur = _estimated_duration(f, durations, repo_root)
        file_durs.append((f, dur))

    # Sort longest first (LPT).
    file_durs.sort(key=lambda x: x[1], reverse=True)

    # Greedy assignment: for each file, add it to the slice with the
    # smallest current total.
    bucket_files: list[list[Path]] = [[] for _ in range(slice_count)]
    bucket_totals: list[float] = [0.0] * slice_count

    for f, dur in file_durs:
        min_idx = min(range(slice_count), key=lambda i: bucket_totals[i])
        bucket_files[min_idx].append(f)
        bucket_totals[min_idx] += dur

    return bucket_files


def _longest_first(
    files: list[Path], durations: dict[str, float], repo_root: Path
) -> list[Path]:
    """Order files for submission: slowest cached duration first.

    The pool starts files in submission order, so a slow file submitted late
    runs alone at the end while the other workers sit idle. Starting the slow
    ones first leaves only short files for the tail. Files without a cached
    duration get _DEFAULT_FILE_DURATION. Ties keep their original order, so an
    empty cache leaves the order unchanged.
    """
    if not durations:
        return files  # skip a path resolve per file when there is nothing to sort by
    return sorted(files, key=lambda f: -_estimated_duration(f, durations, repo_root))


def _slice_files(
    files: list[Path],
    slice_index: int,
    slice_count: int,
    durations: dict[str, float],
    repo_root: Path,
) -> list[Path]:
    """Return the subset of *files* belonging to slice *slice_index*.

    Every slice job computes the partition on its own, so it must come only from
    the checkout: a duration cache restored separately per job can differ (a main
    push saves a newer one in between) and silently drop or double-run files.
    Sorted round-robin balances within seconds of timed LPT at this suite size.

    ``slice_index`` is 1-indexed (1..slice_count) for ergonomics —
    ``--slice 1/4`` reads more naturally than ``--slice 0/4``.
    """
    if slice_count < 2:
        return files
    if not (1 <= slice_index <= slice_count):
        print(
            f"error: --slice index must be 1..{slice_count}, got {slice_index}",
            file=sys.stderr,
        )
        sys.exit(2)

    bucket_files = _compute_lpt_slices(sorted(files), slice_count, {}, repo_root)

    target = bucket_files[slice_index - 1]
    target_dur = sum(_estimated_duration(f, durations, repo_root) for f in target)
    total_dur = sum(
        _estimated_duration(f, durations, repo_root) for bucket in bucket_files for f in bucket
    )
    print(
        f"Slice {slice_index}/{slice_count}: {len(target)} files "
        f"(~{target_dur:.0f}s estimated of {total_dur:.0f}s total)",
        flush=True,
    )

    return target


def _make_stdio_glyph_safe() -> None:
    """Keep status glyphs from killing the runner on narrow console encodings.

    On native Windows, piped or legacy-console stdio defaults to a locale
    codec (usually cp1252) that cannot encode the ✓/✗ progress glyphs — the
    first per-file status line then dies with UnicodeEncodeError before a
    single test result is reported. Declare the runner's own output UTF-8
    (what CI and every modern terminal already are), with errors="replace"
    as the can't-crash backstop; where the encoding can't be changed, fall
    back to errors="replace" alone so glyphs degrade to "?" instead of
    killing the run. On already-UTF-8 stdio this is a no-op.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            try:
                reconfigure(errors="replace")
            except Exception:
                pass


def _pytest_flag_error(tokens: list[str]) -> Optional[str]:
    """Return pytest's own complaint about the bare passthrough tokens, if any.

    A mistyped flag (``--jbs``) that is not one of OUR options used to be
    forwarded to every per-file pytest, so the run discovered the whole suite
    and each file died with ``unrecognized arguments`` — an hours-long way to
    learn about a typo. Ask pytest's own argparse parser (with the installed
    plugins loaded, so ``-n``/``--timeout`` count) which tokens it does not
    know; argparse handles the attached-value (``-rA``), combined-flag
    (``-xvs``) and ``-k expr`` forms for us. A known flag with a bad or
    missing value (``--tb`` alone) makes that parser raise ``UsageError``;
    it is reported the same way instead of once per discovered file. Only
    if the parser cannot be built is the check skipped and tokens forwarded
    as before.
    """
    try:
        from _pytest.config import UsageError, get_config

        config = get_config()
        config.pluginmanager.load_setuptools_entrypoints("pytest11")
        parser = config._parser.optparser
    except Exception:
        return None
    try:
        _, unknown = parser.parse_known_args(tokens)
    except UsageError as exc:
        # "usage: ...\n<prog>: error: argument --tb: expected one argument"
        return str(exc).rsplit("error: ", 1)[-1].strip()
    unknown = [tok for tok in unknown if tok.startswith("-")]
    return f"unrecognized arguments: {' '.join(unknown)}" if unknown else None


def _report_skips(
    skipped_files: list[tuple[Path, int]], repo_root: Path,
) -> bool:
    """--fail-on-skip: a skip is a failure of the lane, not of a test.

    Decided from pytest's parsed per-file counts, never from the progress
    line's display format. Returns True when the run must fail.
    """
    total = sum(n for _, n in skipped_files)
    if not total:
        return False
    print()
    print(f"=== ✗ {total} test{'s' if total != 1 else ''} SKIPPED under --fail-on-skip. This is NOT a pass. ===")
    for file, n in sorted(skipped_files, key=lambda item: str(item[0])):
        print(f"  {_format_file(file, repo_root)}  ({n} skipped)")
    return True


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


# A file that dies while importing/collecting is interrupted by pytest with
# exit 2 and ``collected 0 items / 1 error``: it has no failed-test count, so
# it must be named as its own cause or a run reads "N passed, 0 failed".
_COLLECTION_ERROR_RE = re.compile(
    r"\d+ errors? during collection|^_+ ERROR collecting ", re.MULTILINE,
)


def _collection_error_reason(output: str) -> str:
    """The one-line cause pytest gave for a file that failed to import/collect."""
    # The traceback's last ``E`` line is whole; the short-summary ``ERROR``
    # line is cut to the terminal width and only stands in under --tb=no.
    lines = output.splitlines()
    for prefix in ("E   ", "ERROR "):
        for line in reversed(lines):
            if line.startswith(prefix):
                return line[len(prefix):].strip()
    return "(see the failure output above)"


def _failure_cause(summary: dict[str, int]) -> str:
    """Bucket key for one failing file, most specific diagnosis first."""
    if summary.get("crashed"):
        return "crashed"
    if summary.get("collect_error"):
        return "collect"
    if summary.get("failed", 0):
        return "failed"
    if summary.get("errors", 0):
        return "errors"
    if summary.get("passed", 0):
        return "nonzero"
    return "none_ran"


# cause -> (header after "=== N file(s) ", per-file detail(output, summary)),
# printed in this order.
_FAILURE_BUCKETS: dict[str, tuple[str, Callable[[str, dict[str, int]], str]]] = {
    "crashed": (
        "where the interpreter CRASHED mid-run (native fault — a real bug, not a "
        "collection error; the tests that did run are not counted)",
        lambda out, _s: out.splitlines()[0],
    ),
    "collect": (
        "that FAILED AT IMPORT/COLLECTION (0 tests ran)",
        lambda out, _s: _collection_error_reason(out),
    ),
    "failed": (
        "with test failures",
        lambda _o, s: f"({_plural(s.get('failed', 0), 'test')} failed)",
    ),
    # Setup/teardown ERRORs with no test failures: under "all tests passed but
    # pytest exited non-zero" they read like a warnings-as-errors quirk.
    "errors": (
        "with pytest ERRORs (fixture setup/teardown; grep '^ERROR ' in the failure output)",
        lambda _o, s: f"({s.get('passed', 0)} passed, {_plural(s.get('errors', 0), 'error')})",
    ),
    "nonzero": (
        "where all tests passed but pytest exited non-zero (warnings-as-errors, hook failures, etc.)",
        lambda _o, s: f"({s.get('passed', 0)} passed)",
    ),
    "none_ran": (
        "where no tests ran (timeout before collection, pytest usage error, etc.)",
        lambda _o, _s: "",
    ),
}


def _print_failure_report(
    failures: list[tuple[Path, str, dict[str, int]]], repo_root: Path,
) -> None:
    """Every failing file's output, then the failures grouped by cause."""
    print()
    print("=== Failure output ===")
    for file, output, _summary in failures:
        print()
        print(f"--- {_format_file(file, repo_root)} ---")
        print(output.rstrip())
    print()
    by_cause: dict[str, list[tuple[Path, str, dict[str, int]]]] = {}
    for failure in failures:
        by_cause.setdefault(_failure_cause(failure[2]), []).append(failure)
    for cause, (header, detail) in _FAILURE_BUCKETS.items():
        group = by_cause.get(cause, [])
        if not group:
            continue
        print(f"=== {_plural(len(group), 'file')} {header} ===")
        for file, output, summary in group:
            print(f"  {_format_file(file, repo_root)}  {detail(output, summary)}".rstrip())


def _summary_notes(
    failures: list[tuple[Path, str, dict[str, int]]],
    total_files: int,
    tests_errored: int,
    files_crashed: int,
    tests_skipped: int,
) -> str:
    """Everything the Summary line must say beyond passed/failed counts.

    ERRORs, crashes and import/collection failures have no failed-test count;
    without these notes a red run reads "N passed, 0 failed" on the one line
    everyone reads, while the exit code says 1.
    """
    notes = ""
    if tests_errored:
        notes += f", {_plural(tests_errored, 'error')}"
    if files_crashed:
        notes += f", {_plural(files_crashed, 'file')} CRASHED"
    if tests_skipped:
        notes += f", {tests_skipped} skipped"
    if failures:
        collect = sum(1 for _f, _o, s in failures if s.get("collect_error"))
        notes += f"; FAILED: {len(failures)} of {_plural(total_files, 'file')}"
        if collect:
            notes += f" ({collect} at import/collection)"
    return notes


def main() -> int:
    _make_stdio_glyph_safe()
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-j", "--jobs", type=int,
                        default=int(os.environ.get("THOR_TEST_WORKERS") or (os.cpu_count() or 4)),
                        help="Parallel worker count (default: $THOR_TEST_WORKERS or cpu_count)")
    parser.add_argument(
        "--paths",
        default=os.environ.get("THOR_TEST_PATHS", ":".join(_DEFAULT_ROOTS)),
        help=(
            "Colon-separated discovery roots (default: 'tests'). On "
            "Windows, ';' also separates and drive letters (C:\\...) are "
            "kept intact."
        ),
    )
    parser.add_argument(
        "--include-integration",
        action="store_true",
        help="Don't skip integration/ e2e/ during discovery",
    )
    parser.add_argument(
        "--file-timeout",
        type=float,
        default=float(
            os.environ.get("THOR_TEST_FILE_TIMEOUT", _DEFAULT_FILE_TIMEOUT_SECONDS)
        ),
        help=(
            "Per-file wall-clock cap in seconds. On timeout, the pytest "
            "subprocess and its full process tree are SIGKILL'd. "
            f"Default: {_DEFAULT_FILE_TIMEOUT_SECONDS}s ({round(_DEFAULT_FILE_TIMEOUT_SECONDS/60)} min), env: THOR_TEST_FILE_TIMEOUT."
        ),
    )
    parser.add_argument(
        "--file-retries",
        type=int,
        default=int(
            os.environ.get("THOR_TEST_FILE_RETRIES", _DEFAULT_FILE_RETRIES)
        ),
        help=(
            "Re-run a failing test FILE this many times in a fresh subprocess "
            "before declaring it failed. A pass-on-retry counts as passed but "
            "is reported as FLAKY in the summary. 0 disables. "
            f"Default: {_DEFAULT_FILE_RETRIES}, env: THOR_TEST_FILE_RETRIES."
        ),
    )
    parser.add_argument(
        "--slice",
        metavar="I/N",
        help=(
            "Run only slice I of N (e.g. --slice 1/4). "
            "Files are distributed across slices using cached durations "
            "so each slice takes roughly equal wall time. "
            "Without a duration cache, files are distributed by count. "
            "Env: THOR_TEST_SLICE (format: I/N)."
        ),
    )
    parser.add_argument(
        "--generate-slices",
        metavar="N",
        type=int,
        help=(
            "Discover test files, distribute them across N slices using "
            "LPT on cached durations, and print a JSON matrix to stdout "
            "then exit (no tests run). The JSON has the shape "
            "'{\"slices\": [{\"index\": 1, \"files\": [\"tests/foo.py\", ...]}, ...]}' "
            "so the CI generate job can feed it directly into a matrix."
        ),
    )
    parser.add_argument(
        "--files",
        metavar="LIST",
        help=(
            "Explicit colon-separated list of test files to run (on "
            "Windows, ';' also separates and drive letters are kept "
            "intact). Bypasses discovery entirely — used by CI matrix "
            "jobs that receive their file list from the generate job. "
            "A whole-suite list (~210 KB) exceeds the kernel's "
            "per-argument cap (MAX_ARG_STRLEN, 128 KiB) and dies with "
            "E2BIG before this script starts — pass it via --files-from."
        ),
    )
    parser.add_argument(
        "--files-from",
        metavar="PATH",
        help=(
            "Read the explicit list of test files from PATH (one per "
            "line, blank lines ignored), or from stdin when PATH is '-'. "
            "File-backed counterpart of --files for lists that exceed "
            "the per-argv-element cap; mutually exclusive with --files."
        ),
    )
    parser.add_argument("--require-paths", action="store_true", help="Refuse to run with no test path (`just test`).")
    parser.add_argument(
        "--fail-on-skip",
        action="store_true",
        help=(
            "Fail the run if any test is skipped. For lanes whose whole point "
            "is coverage a skip would hide (e.g. the real SSH/Docker backend "
            "tests, which skip when their host is not wired through)."
        ),
    )
    parser.add_argument(
        "paths_positional",
        nargs="*",
        metavar="PATH",
        help=(
            "Restrict discovery to these paths (directories or .py files). "
            "Mutually exclusive with --paths. Anything after a literal '--' "
            "separator is passed through to each per-file pytest invocation."
        ),
    )
    # Split argv into "our flags + positional paths" vs "pytest passthrough".
    #
    # Two ways to pass args through to the per-file pytest invocation:
    #   1. Explicit ``--`` separator: everything after it goes to pytest.
    #   2. Bare pytest flags anywhere before ``--``: any token starting with
    #      ``-`` that isn't one of OUR options is routed to pytest, so a bare
    #      ``-q`` / ``-v`` / ``-x`` / ``--tb=long`` / ``-k expr`` "just works"
    #      without the developer remembering the ``--``. This matches the
    #      docstring's promise and pytest muscle-memory.
    #
    # The subtlety bare-flag routing must handle: value-taking pytest flags
    # given in space-separated form (``-k expr``, ``-m mark``, ``-p plugin``,
    # ``-o name=val``). Naively, ``expr`` would look like a positional path and
    # clobber discovery. We peel the following token along with such flags so
    # it never reaches our positional ``paths``. ``=``-joined forms
    # (``-k=expr``, ``--tb=long``) are self-contained and need no lookahead.
    OUR_FLAGS = {
        "-h", "--help", "-j", "--jobs", "--paths", "--include-integration",
        "--file-timeout", "--file-retries", "--slice", "--generate-slices", "--files",
        "--files-from", "--fail-on-skip", "--require-paths",
    }
    # pytest short flags that consume the NEXT token as their value.
    PYTEST_VALUE_FLAGS = {"-k", "-m", "-p", "-o", "-c", "-r", "-W"}

    def _is_our_flag(tok: str) -> bool:
        # Match exact (``-j``, ``--paths``), ``=``-joined (``--paths=x``),
        # and attached short-value (``-j4``) forms of our own options.
        if tok in OUR_FLAGS:
            return True
        head = tok.split("=", 1)[0]
        if head in OUR_FLAGS:
            return True
        # Attached short value, e.g. ``-j4`` → ``-j``.
        if len(tok) > 2 and tok[:2] in OUR_FLAGS and not tok[1] == "-":
            return True
        return False

    argv = sys.argv[1:]
    # argparse treats a bare "-" as a positional, so "--files-from -"
    # would die with "expected one argument" before our code ever runs.
    # Normalize to the "="-joined form, which argparse accepts.
    if "--files-from" in argv:
        i = argv.index("--files-from")
        if i + 1 < len(argv) and argv[i + 1] == "-":
            argv[i : i + 2] = ["--files-from=-"]
    if "--" in argv:
        sep = argv.index("--")
        before, explicit_passthrough = argv[:sep], argv[sep + 1 :]
    else:
        before, explicit_passthrough = argv, []

    our_args: list[str] = []
    bare_passthrough: list[str] = []
    i = 0
    while i < len(before):
        tok = before[i]
        if tok.startswith("-") and not _is_our_flag(tok):
            bare_passthrough.append(tok)
            # Pull the value token for space-separated value flags.
            if tok in PYTEST_VALUE_FLAGS and i + 1 < len(before):
                bare_passthrough.append(before[i + 1])
                i += 2
                continue
        else:
            our_args.append(tok)
        i += 1

    args = parser.parse_args(our_args)

    # Bare tokens are validated against pytest's option set so a typo fails
    # here with usage instead of once per discovered file. Anything after a
    # literal ``--`` is the caller's explicit choice and is forwarded as-is.
    if bare_passthrough:
        flag_error = _pytest_flag_error(bare_passthrough)
        if flag_error:
            parser.error(flag_error)

    # ── Node-id selectors → file + ``-k`` filter ────────────────────────────
    # This runner is FILE-granular: it spawns one ``pytest <file>`` per test
    # file. A pytest node id (``tests/foo.py::TestBar::test_baz``) is not an
    # existing path, so discovery silently dropped it and the run exited with
    # "No test files to run" — the selector looked accepted but nothing ran.
    # Translate instead: run the FILE and narrow with ``-k`` on the last
    # segment, which is what the caller meant.
    node_id_selectors: list[tuple[str, str]] = []
    if args.paths_positional:
        translated: list[str] = []
        for raw in args.paths_positional:
            if "::" not in raw:
                translated.append(raw)
                continue
            file_part, _, selector = raw.partition("::")
            leaf = selector.rsplit("::", 1)[-1]
            # Strip a parametrized id (``test_x[case]``) down to the function
            # name; ``-k`` matches substrings, and brackets are -k syntax.
            leaf = leaf.split("[", 1)[0]
            node_id_selectors.append((raw, leaf))
            translated.append(file_part)
        if node_id_selectors:
            args.paths_positional = translated
            keys = [leaf for _, leaf in node_id_selectors]
            expr = " or ".join(dict.fromkeys(keys))
            for raw, leaf in node_id_selectors:
                print(
                    f"note: '{raw}' is a pytest node id; this runner is "
                    f"file-granular. Running the file with -k {leaf!r}.",
                    file=sys.stderr,
                )
            # Only inject -k when the caller didn't pass one themselves; their
            # explicit filter wins over our inferred one.
            if not any(
                t == "-k" or t.startswith("-k=") or (t.startswith("-k") and len(t) > 2)
                for t in bare_passthrough + explicit_passthrough
            ):
                bare_passthrough = bare_passthrough + ["-k", expr]

    # Bare flags run before any explicit ``--`` passthrough so ordering is
    # intuitive (``run_tests.sh tests/foo.py -q -- --tb=long`` → ``-q --tb=long``).
    pytest_passthrough = bare_passthrough + explicit_passthrough

    # Parse --slice (or THOR_TEST_SLICE) early so we can exit on bad input
    # before doing any expensive discovery.
    slice_raw = args.slice or os.environ.get("THOR_TEST_SLICE")
    # Read once, here: test processes inherit this env, and a runner they start (the
    # runner's own probe tests) must run its whole file set, not "its" slice of it.
    os.environ.pop("THOR_TEST_SLICE", None)
    slice_index: int | None = None
    slice_count: int = 1
    if slice_raw:
        try:
            idx_s, count_s = slice_raw.split("/", 1)
            slice_index = int(idx_s)
            slice_count = int(count_s)
        except (ValueError, AttributeError):
            print(f"error: --slice must be I/N (e.g. 1/4), got: {slice_raw!r}", file=sys.stderr)
            sys.exit(2)

    repo_root = Path(__file__).resolve().parent.parent

    files, roots = _select_files(args, pytest_passthrough, repo_root)

    if not files:
        print("No test files to run", file=sys.stderr)
        return 1

    # --generate-slices: compute LPT distribution and emit JSON, then exit.
    if args.generate_slices is not None:
        durations = _load_durations(repo_root)
        slices = _compute_lpt_slices(
            files, args.generate_slices, durations, repo_root
        )
        matrix = {
            "slice": [
                {
                    "index": i + 1,
                    "files": ":".join(_format_file(f, repo_root) for f in bucket),
                }
                for i, bucket in enumerate(slices)
            ]
        }
        # Print to stdout so the CI step can capture it with $().
        print(json.dumps(matrix))
        return 0

    # Count individual tests per file
    test_counts = _approximately_count_tests(files, repo_root)
    approx_total_tests = sum(test_counts.values())

    # Apply slicing if requested (partition from the checkout alone; see _slice_files).
    if slice_index is not None:
        durations = _load_durations(repo_root)
        files = _slice_files(files, slice_index, slice_count, durations, repo_root)
        # Recount after slicing.
        test_counts = {f: test_counts[f] for f in files if f in test_counts}
        approx_total_tests = sum(test_counts.values())

    if roots:
        roots_str = [str(r.relative_to(repo_root)) if r.is_relative_to(repo_root) else str(r) for r in roots]
        print(
            f"Discovered {len(files)} test files (~{approx_total_tests} tests) under "
            f"{roots_str}; running with -j {args.jobs}",
            flush=True,
        )
    else:
        print(
            f"Running {len(files)} test files (~{approx_total_tests} tests) "
            f"with -j {args.jobs}",
            flush=True,
        )

    # Capture and print on completion (out-of-order is fine — keeps the
    # terminal clean rather than interleaving N parallel pytest outputs).
    failures: list[tuple[Path, str, dict[str, int]]] = []
    file_times: list[tuple[Path, float]] = []  # (file, subprocess_wall) for distribution
    started = time.monotonic()
    files_done = 0
    tests_done = 0
    pass_count = 0
    fail_count = 0
    tests_passed = 0
    tests_failed = 0
    tests_skipped = 0
    skipped_files: list[tuple[Path, int]] = []
    # pytest setup/teardown ERRORs ("41 passed, 7 errors"). Not failures, but
    # they make pytest exit non-zero, so the Summary line must name them or it
    # reads "0 failed" under an exit code of 1.
    tests_errored = 0
    # Every collected outcome, not just pass/fail: a legitimately all-skipped
    # (platform-gated) file reports "2 skipped" and must NOT trip the
    # nothing-ran guard, whereas a file that died before collection reports
    # nothing at all and must.
    tests_collected = 0
    files_crashed = 0
    lock = threading.Lock()

    def _on_done(file: Path, started_at: float, fut: Future[tuple[Path, int, str, dict[str, int], float]]) -> None:
        nonlocal files_done, tests_done, pass_count, fail_count, tests_passed, tests_failed, tests_skipped
        nonlocal tests_collected, files_crashed, tests_errored
        n_tests = test_counts.get(file, 0)
        try:
            fpath, rc, output, summary, subproc_wall = fut.result()
        except Exception as exc:
            with lock:
                files_done += 1
                tests_done += n_tests
                fail_count += 1
                failures.append((file, f"runner crashed: {exc!r}", {}))
                _print_progress(
                    tests_done, approx_total_tests, file, 1,
                    time.monotonic() - started_at,
                    repo_root, tests_passed, tests_failed,
                    test_counts,
                    subproc_wall=0.0,
                )
            return
        with lock:
            files_done += 1
            tests_done += n_tests
            # Accumulate test-level counts from parsed summary.
            tests_passed += summary.get("passed", 0)
            tests_failed += summary.get("failed", 0)
            tests_skipped += summary.get("skipped", 0)
            if summary.get("skipped", 0):
                skipped_files.append((fpath, summary["skipped"]))
            tests_errored += summary.get("errors", 0)
            files_crashed += summary.get("crashed", 0)
            tests_collected += sum(
                summary.get(k, 0)
                for k in ("passed", "failed", "skipped", "errors", "xfailed", "xpassed")
            )
            file_times.append((fpath, subproc_wall))
            if rc == 0:
                pass_count += 1
            else:
                fail_count += 1
                failures.append((fpath, output, summary))
            _print_progress(
                tests_done, approx_total_tests, fpath, rc,
                time.monotonic() - started_at,
                repo_root, tests_passed, tests_failed,
                test_counts,
                file_summary=summary,
                subproc_wall=subproc_wall,
            )
            if rc != 0:
                _print_inline_failure(fpath, output, repo_root, pytest_passthrough)

    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    _sweep_killed_run_roots(_runner_scratch_root())

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        # Duration cache for the timeout scaler: known-slow files get
        # proportional headroom instead of a false timeout-kill under
        # CI load (see _effective_file_timeout).
        timeout_durations = _load_durations(repo_root)
        futures: list[Future] = []
        for file in _longest_first(files, timeout_durations, repo_root):
            t0 = time.monotonic()
            fut = pool.submit(
                _run_one_file, file, pytest_passthrough, repo_root,
                _effective_file_timeout(
                    file, repo_root, args.file_timeout, timeout_durations
                ),
                args.file_retries,
            )
            fut.add_done_callback(lambda f, file=file, t0=t0: _on_done(file, t0, f))
            futures.append(fut)
        # Block until everything's done. ThreadPoolExecutor.__exit__ waits
        # for all submitted work, but doing it explicitly here makes the
        # control flow obvious.
        for fut in futures:
            fut.result() if fut.exception() is None else None

    elapsed = time.monotonic() - started
    print()
    pct = min(100, (tests_done / approx_total_tests * 100)) if approx_total_tests else 0
    notes = _summary_notes(failures, len(files), tests_errored, files_crashed, tests_skipped)
    print(f"=== Summary: {len(files)} files, {tests_passed} tests passed, {tests_failed} failed{notes} ({pct:.0f}% complete) in {elapsed:.1f}s ({args.jobs} workers) ===")

    # Host-OS gating note: tests marked for another OS were skipped by the
    # conftest hook, not run. Say so explicitly — a green local run on Linux
    # proves nothing about the platforms("windows") tests, and the reader
    # should know where they DO run rather than misreading skips as coverage.
    off_host = _off_host_marker_files(files)
    if off_host:
        print()
        for spec, n in sorted(off_host.items()):
            lanes = ", ".join(_LANES[lane] for lane in sorted(spec_hosts(spec)))
            print(
                f"  note: platforms({spec!r}) tests (in {n} file{'s' if n != 1 else ''}) were "
                f"SKIPPED on this host ({sys.platform}); they run on {lanes}."
            )

    # Zero tests collected across the WHOLE run is NOT a pass. Per-file rc=5
    # is deliberately tolerated above (platform-gated files), but if NOTHING
    # ran anywhere the invocation itself was broken — a venv without pytest, a
    # -k/-m filter that matched nothing, or collection erroring everywhere.
    # The summary line above reads green at a glance ("0 failed ... 100%
    # complete"), which has been misread as a successful verification, so say
    # it plainly AND fail the exit code.
    no_tests_ran_at_all = bool(files) and tests_collected == 0 and not files_crashed
    if no_tests_ran_at_all:
        print()
        print(
            "=== ✗ NO TESTS RAN — 0 collected across "
            f"{len(files)} file{'s' if len(files) != 1 else ''}. "
            "This is NOT a pass. ==="
        )
        print(
            "  Common causes: the selected venv has no pytest; a -k/-m filter "
            "matched nothing; or collection errored in every file."
        )
        print("  Check the per-file output above for the real error.")

    # Flaky files: failed once, passed on the automatic retry. Green, but
    # loudly reported so they get fixed instead of silently re-flaking.
    if _FLAKY_RESULTS:
        print()
        print(f"=== ⚠ {len(_FLAKY_RESULTS)} FLAKY file{'s' if len(_FLAKY_RESULTS) != 1 else ''} (failed once, passed on retry — fix these) ===")
        for f, output in _FLAKY_RESULTS:
            print(f"  {_format_file(f, repo_root)}")
            print(output.rstrip())

    # Save durations for future runs (LPT slicing and the per-file timeout
    # scaler, see _effective_file_timeout). _save_durations merges with any
    # existing cache so entries from previous runs aren't lost.
    clean_times = _clean_pass_durations(
        file_times, failures, _FLAKY_RESULTS,
    )
    if clean_times:
        _save_durations(clean_times, repo_root)
        print(f"  Durations cached to {_DURATIONS_FILE} ({len(clean_times)} files)")

    # Per-file time distribution (throwaway diagnostic — shows how
    # subprocess time is distributed so we can see if startup dominates).
    if file_times:
        times = sorted([t for _, t in file_times])
        total_subproc = sum(times)
        median_t = times[len(times) // 2]
        p50 = median_t
        p90 = times[int(len(times) * 0.90)]
        p95 = times[int(len(times) * 0.95)]
        p99 = times[min(int(len(times) * 0.99), len(times) - 1)]
        max_t = times[-1]
        # How many files finish in <1s? That's roughly "just startup".
        fast = sum(1 for t in times if t < 1.0)
        fast_2s = sum(1 for t in times if t < 2.0)
        print()
        print("=== Per-file subprocess time distribution ===")
        print(f"  Files:   {len(times)}")
        print(f"  Total subprocess CPU-wall: {total_subproc:.1f}s  (runner wall: {elapsed:.1f}s, parallelism: {args.jobs}x)")
        print(f"  P50: {p50:.2f}s  P90: {p90:.2f}s  P95: {p95:.2f}s  P99: {p99:.2f}s  Max: {max_t:.2f}s")
        print(f"  <1s: {fast} files ({fast/len(times)*100:.0f}%)  <2s: {fast_2s} files ({fast_2s/len(times)*100:.0f}%)")
        # Top 10 slowest files — likely the ones dragging the run.
        slowest = sorted(file_times, key=lambda x: x[1], reverse=True)[:10]
        print("  Top 10 slowest:")
        for f, t in slowest:
            print(f"    {t:>6.2f}s  {_format_file(f, repo_root)}")

    skips_fail_the_run = bool(args.fail_on_skip) and _report_skips(skipped_files, repo_root)

    if failures:
        _print_failure_report(failures, repo_root)
        return 1

    if no_tests_ran_at_all or skips_fail_the_run:
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
