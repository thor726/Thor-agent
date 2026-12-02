"""The hardline floor's command-position groups stay linear on blank-line runs.

Each probe runs in a subprocess with a timeout: a regressed pattern holds the GIL in C (``re``) for
tens of seconds, so an in-process timing assertion would hang pytest.
"""
import os
import subprocess
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.mark.parametrize(("small_build", "build"), [
    # A busybox run after a blank-line run: every newline re-split the `busybox ` repeats.
    ('"echo hi" + "\\n" * 100 + "busybox " * 12 + "x"',
     '"echo hi" + "\\n" * 400 + "busybox " * 50 + "x"'),
    # Directory runs between blank lines: every newline re-split the path components.
    ('("\\n" * 5 + "a/" * 5) * 75',
     '("\\n" * 20 + "a/" * 20) * 300'),
    ('"echo hi" + "\\n" * 100 + "a/" * 50 + "x"',
     '"echo hi" + "\\n" * 400 + "a/" * 200 + "x"'),
])
def test_command_position_groups_finish_on_blank_line_runs(small_build, build):
    # Scaling, not a wall clock: the subprocess spawn + import alone can exceed the old
    # 3 s bound on a loaded runner, and the scan itself is linear (0.21/0.57/0.76 s at
    # 75/150/300 blank-line groups, quiet). Interleaved best-of-3 per size, judged per
    # rep: the margin (big - 8*small) of the best rep, so a load spike landing on the
    # long big measurement cannot pair with a quiet small one and inflate the ratio.
    code = (
        "import time\n"
        "from tools.approval_detection import detect_dangerous_command, detect_hardline_command\n"
        "detect_hardline_command('ls')\n"
        f"small = {small_build}\n"
        f"command = {build}\n"
        "best = None\n"
        "for _ in range(3):\n"
        "    t0 = time.perf_counter()\n"
        "    detect_hardline_command(small); detect_dangerous_command(small)\n"
        "    t_small = time.perf_counter() - t0\n"
        "    t0 = time.perf_counter()\n"
        "    detect_hardline_command(command); detect_dangerous_command(command)\n"
        "    t_big = time.perf_counter() - t0\n"
        "    margin = t_big - 8.0 * t_small\n"
        "    if best is None or margin < best[0]:\n"
        "        best = (margin, t_small, t_big)\n"
        "assert detect_hardline_command(command) == (False, None)\n"
        "assert best[0] < 0.5, best\n"
    )
    # Pin the checkout under test: a bare `python -c` resolves `tools` through the venv's editable
    # install (the primary clone), not through the worktree pytest is running in.
    env = {**os.environ, "PYTHONPATH": REPO_ROOT}
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60, cwd=REPO_ROOT, env=env)
