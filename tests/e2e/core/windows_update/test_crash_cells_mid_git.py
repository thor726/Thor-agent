"""``thor update`` killed mid-flight on native Windows: the held-write cells.

The shared machinery (kill points, the held git filter, the orphan watch, the
recovery assertions) lives in ``tests/e2e/core/windows_update/_crash_cells.py``.
This file runs the three cells whose kill lands inside a held write:

* ``orphaned_update``: only ``windows.ps1`` killed (no ``/T``); its ``thor update``
  keeps running and must finish with the marker LIVE until it exits, then gone;
* ``mid_git``: killed inside the fast-forward's checkout, a smudge filter holding
  ``git merge`` while it writes ``thor_constants.py`` (index.lock held);
* ``mid_git_bootstrap``: the same, holding ``thor_bootstrap.py`` — the repair's own
  entry — so the killed merge unlinks the launch code itself.

These run last in the original single-file journey (a tree the launch cannot
repair is the hardest state for the restore to hand on); split off here onto
their own machine because one file ran all six cells and was SIGKILL'd at the
3600 s per-file timeout on the loaded release runner (rc.10 run 46863234956).
"""

from __future__ import annotations

import pytest

from tests.e2e.core.windows_update._crash_cells import (
    CELLS_RAN_MANIFEST_MID_GIT,
    MARKER,
    RUNTIME_FILES,
    UPDATE_DONE,
    UPDATE_TIMEOUT,
    _GitHold,
    _assert_recovered,
    _assert_tree_is,
    _cli_update,
    _crash,
    _orphan,
    _orphan_completed,
    _orphan_gap_excuse,
    _tree_text,
    crash_journey,
)
from tests.e2e.core.windows_update._machine import (
    REQUIRES_OPT_IN,
    Journey,
    fail_with,
    failure_line,
)

pytestmark = [pytest.mark.platforms("windows"), pytest.mark.integration,
              pytest.mark.live_system_guard_bypass, REQUIRES_OPT_IN]


def _cells(machine, srv):
    hold = _GitHold(machine)
    boot_hold = _GitHold(machine, "thor_bootstrap.py")
    return (
        ("orphaned_update", lambda: _orphan(machine, srv, "orphan")),
        # Last: their hold edits the install's git config, and a tree the launch
        # cannot repair is the hardest state for the restore to hand on.
        ("mid_git", lambda: _crash(machine, srv, "mid-git",
                                   _cli_update(machine, "mid-git-update"), hold.point, hold)),
        ("mid_git_bootstrap", lambda: _crash(
            machine, srv, "mid-git-bootstrap", _cli_update(machine, "mid-git-bootstrap-update"),
            boot_hold.point, boot_hold, runtime_files=("thor_bootstrap.py", *RUNTIME_FILES))),
    )


@pytest.fixture(scope="module")
def journey(tmp_path_factory):
    with crash_journey(tmp_path_factory, _cells, label="crash-git",
                       manifest_name=CELLS_RAN_MANIFEST_MID_GIT) as j:
        yield j


# Red on main (wine2e run 37139409703): the killed git leaves .git/index.lock, which
# thor_cli/gitlock.py only sweeps once it is 10 minutes old, and the launch-time
# interrupted-pull repair (thor_cli/_early_recovery.py) dies with WinError 2 on a
# machine whose only Git is the installer's private copy — so the next update refuses.
# Fixed by #132361. Until round 6 every green run killed at fetch (index.lock never
# existed); the hold now lands the kill inside the merge's checkout, lock held.
#
# What that exposed (native run 37190464303): the launcher imported thor_constants from the
# checkout before `import thor_bootstrap`, whose restore_interrupted_pull is the repair, so a
# merge killed after git unlinked thor_constants.py bricked every launch. Fixed in #132361
# (launchers reach the repair first); this cell asserts recovery outright.
def test_update_killed_mid_git_leaves_a_runnable_install(journey: Journey) -> None:
    r = journey["mid_git"]
    assert r["index_lock_after_kill"], fail_with(
        journey.machine, f"mid_git: the kill did not land inside git's checkout (killed at {r['seen']}, "
                         f"no .git/index.lock after it): this cell proves nothing about a merge-time kill")
    _assert_recovered(journey, "mid_git")


# The repair's own entry: thor_bootstrap.py unlinked by the killed merge. Red before #132361
# round 8 (D1): every launch died importing it, the marker kept, the tree never restored.
def test_update_killed_writing_the_launch_repairs_own_code_leaves_a_runnable_install(journey: Journey) -> None:
    r = journey["mid_git_bootstrap"]
    assert r["index_lock_after_kill"] and r["held_missing_after_kill"], fail_with(
        journey.machine, f"mid_git_bootstrap: the kill did not leave git's checkout holding with "
                         f"thor_bootstrap.py unlinked (killed at {r['seen']}, index.lock="
                         f"{r['index_lock_after_kill']}, unlinked={r['held_missing_after_kill']})")
    _assert_recovered(journey, "mid_git_bootstrap")


def test_desktop_handoff_script_killed_alone_keeps_the_marker_live_until_its_update_ends(
        journey: Journey) -> None:
    m, r = journey.machine, journey["orphaned_update"]
    assert r["orphan_finished"], fail_with(
        m, f"orphaned_update: the orphaned thor update was still running {UPDATE_TIMEOUT:.0f}s after "
           f"the script died")
    assert _orphan_completed(r), fail_with(
        m, f"orphaned_update: the thor update orphaned by the dead script did not finish the update "
           f"(rc={r['orphan_rc']}, '{UPDATE_DONE}' logged={r['orphan_reported_done']}, "
           f"its receipt's outcome={r['orphan_receipt']}, "
           f"tree {_tree_text(r['tree_after_orphan'])}, target {r['target']}; marker holders seen: {r['holders']})")
    _assert_tree_is(m, "orphaned_update", "after the orphaned update finished", r["tree_after_orphan"],
                    {"target": r["target"]}, r["target"])
    turn = r["turn"]
    assert turn.ok, fail_with(m, "orphaned_update: the launch after the orphaned update ran no turn", turn.run)
    follow = r["follow_up"]
    assert follow.returncode == 0 and not r["marker_final"], fail_with(
        m, f"orphaned_update: the next update did not complete cleanly (rc={follow.returncode}, "
           f"marker left={r['marker_final']}): {failure_line(follow)}", follow)
    _assert_tree_is(m, "orphaned_update", "after the next update", r["tree_final"],
                    {"target": r["target"]}, r["target"], follow)
    # The marker contract last: the batch-owned gap, so its xfail can hide nothing above.
    gaps = []
    if r["dead_while_running"] is not None:
        gaps.append(f"{MARKER} read DEAD {r['dead_while_running'][0]}s after the script died while its "
                    f"thor update still ran: {r['dead_while_running'][1]} (at kill: {r['marker_at_kill']!r})")
    if r["marker_after_orphan"] is not None:
        gaps.append(f"{MARKER} survived the orphaned update's exit: {r['marker_after_orphan_text']}")
    with _orphan_gap_excuse():
        assert not gaps, fail_with(m, "orphaned_update: " + "; ".join(gaps))
