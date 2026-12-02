"""``thor update`` killed mid-flight on native Windows, then the user's next launch.

The shared machinery (kill points, the held git filter, the orphan watch, the
recovery assertions) lives in ``tests/e2e/core/windows_update/_crash_cells.py``.
This file runs the three cells that kill the update's own tree:

* ``mid_fetch``: killed while the update's ``git fetch`` child runs;
* ``tree_moved``: killed right after the checkout moved to the target;
* ``desktop_handoff``: the Desktop hand-off script's whole tree killed while its
  ``thor update`` child runs.

The held-write cells (``orphaned_update``, ``mid_git``, ``mid_git_bootstrap``) run
in ``test_crash_cells_mid_git.py`` on their own machine: one file ran all six
cells inside a single module fixture and was SIGKILL'd at the 3600 s per-file
timeout on the loaded release runner (rc.10 run 46863234956).
"""

from __future__ import annotations

import pytest

from tests.e2e.core.windows_update._crash_cells import (
    CELLS_RAN_MANIFEST,
    _assert_recovered,
    _cli_update,
    _crash,
    _git_fetching,
    _handoff,
    _tree_moved,
    _update_child,
    crash_journey,
)
from tests.e2e.core.windows_update._machine import (
    REQUIRES_OPT_IN,
    Journey,
)

pytestmark = [pytest.mark.platforms("windows"), pytest.mark.integration,
              pytest.mark.live_system_guard_bypass, REQUIRES_OPT_IN]


def _cells(machine, srv):
    return (
        ("mid_fetch", lambda: _crash(machine, srv, "mid-fetch",
                                     _cli_update(machine, "mid-fetch-update"), _git_fetching)),
        ("tree_moved", lambda: _crash(machine, srv, "tree-moved",
                                      _cli_update(machine, "tree-moved-update"), _tree_moved)),
        ("desktop_handoff", lambda: _crash(machine, srv, "handoff",
                                           _handoff(machine, "handoff-script"), _update_child)),
    )


@pytest.fixture(scope="module")
def journey(tmp_path_factory):
    with crash_journey(tmp_path_factory, _cells, label="crash",
                       manifest_name=CELLS_RAN_MANIFEST) as j:
        yield j


def test_update_killed_mid_fetch_leaves_a_runnable_install(journey: Journey) -> None:
    _assert_recovered(journey, "mid_fetch")


def test_update_killed_after_the_tree_moved_leaves_a_runnable_install(journey: Journey) -> None:
    _assert_recovered(journey, "tree_moved")


def test_desktop_handoff_killed_mid_run_leaves_a_runnable_install(journey: Journey) -> None:
    _assert_recovered(journey, "desktop_handoff")
