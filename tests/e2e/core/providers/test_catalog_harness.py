"""Unit tests for the catalog E2E harness itself (no thor turn).

Covers the timeout-path process reaping in ``_catalog_helpers.run_thor``: a turn
spawns a gateway subprocess, and killing only the CLI child orphans it. The
helpers below are the seam ``run_thor`` uses (snapshot descendants, then reap
them); these tests pin that seam with plain sleep processes, not a turn. The
sleepers self-limit to 60 s, so a test aborted mid-run can never leak a
process past the file timeout.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tests.e2e.core.providers._catalog_helpers import _descendant_pids, _reap_pids
from tests.waiting import wait_until

# A parent that spawns one sleeper grandchild, prints its pid, then sleeps.
# The grandchild's own 60 s sleep bounds any leak if the test dies mid-run.
_SPAWN_TREE = (
    "import subprocess, sys, time\n"
    "grandchild = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
    "print(grandchild.pid, flush=True)\n"
    "time.sleep(60)\n"
)


def _spawn_tree() -> tuple[subprocess.Popen, int]:
    """Start the parent; returns (parent, grandchild pid) once the grandchild exists."""
    parent = subprocess.Popen(
        [sys.executable, "-c", _SPAWN_TREE],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    assert parent.stdout is not None
    return parent, int(parent.stdout.readline().strip())


def _alive(pid: int) -> bool:
    """True while the pid exists as a live process.

    A SIGKILLed grandchild whose parent never reaps it stays a zombie: it
    still answers ``os.kill(pid, 0)`` but is dead for every purpose here
    (same rule as ``test_entire_tree_is_sigkilled_not_just_parent``'s
    ``_pid_dead``), so read the state out of /proc instead of probing.
    """
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, ValueError, IndexError):
        return False
    return state != "Z"


def _cleanup(parent: subprocess.Popen, grandchild: int) -> None:
    # Reap the grandchild FIRST, while the parent is still alive: once the
    # parent dies the grandchild is reparented to init and the test
    # live-system guard refuses the kill (same order ``run_thor`` uses).
    _reap_pids([grandchild])
    if parent.poll() is None:
        parent.kill()
    parent.wait()


@pytest.mark.platforms("linux")  # /proc pid checks
def test_descendant_pids_finds_grandchild() -> None:
    parent, grandchild = _spawn_tree()
    try:
        assert grandchild in _descendant_pids(parent.pid)
    finally:
        _cleanup(parent, grandchild)


@pytest.mark.platforms("linux")  # /proc pid checks
def test_reap_pids_kills_listed_processes() -> None:
    parent, grandchild = _spawn_tree()
    try:
        assert _alive(grandchild)
        _reap_pids([grandchild])
        wait_until(
            lambda: not _alive(grandchild), timeout=10, what="reaped grandchild to exit"
        )
    finally:
        _cleanup(parent, grandchild)
