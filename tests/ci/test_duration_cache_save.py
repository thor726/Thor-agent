"""The duration-cache save step must run even when its shard fails.

rc.16 (run 47511395714) proved the failure mode: every ``Run tests`` shard
failed, so the ``Save per-file duration cache (main only)`` step — whose
``if:`` carried the default ``success()`` status check — was skipped in all
three shards. No cache was ever written on main, the next restore stayed
empty, and every Slice line read ``2683 files (~5366s estimated of 16098s
total)``: LPT and the 3x timeout scaler never activated. A self-reinforcing
empty cache.

Contract (read from the real ``.github/workflows/tests.yml``):

- the save step runs regardless of the ``Run tests`` outcome (``always()``),
- it still only writes on main pushes (``event_name == 'push'``,
  ``ref == 'refs/heads/main'``),
- it still only writes when the runner actually produced a cache file
  (``hashFiles('test_durations.json') != ''``) — a killed run or a run with
  zero clean first-attempt passes writes nothing, so the step stays skipped
  and the previous good cache entry (saved under its own run-id key) is not
  shadowed by an empty one.

``hashFiles`` itself is deliberately unmodelled by ``tests.ci._gha_expr``
("fail, never guess"), so the conjuncts are checked as the exact guards the
step declares rather than evaluated — the semantics that matter here is the
status function, which is what changed.
"""
from pathlib import Path

from ruamel.yaml import YAML

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/tests.yml"
SAVE_STEP = "Save per-file duration cache (main only)"


def _save_step_if() -> str:
    doc = YAML(typ="base").load(WORKFLOW.read_text(encoding="utf-8"))
    steps = doc["jobs"]["test"]["steps"]
    step = next(s for s in steps if s.get("name") == SAVE_STEP)
    assert step["uses"].startswith("actions/cache/save@"), step["uses"]
    assert step["with"]["path"] == "test_durations.json"
    return str(step["if"])


def test_save_step_runs_even_when_run_tests_fails():
    """The fix: ``always()`` so a failed shard still saves its clean durations."""
    assert "always()" in _save_step_if()


def test_save_step_still_main_only_and_guarded_by_cache_file():
    """The guards must survive the fix: main pushes only, and only when the
    runner actually wrote a cache file (never an empty/overwriting save)."""
    condition = _save_step_if()
    assert "github.event_name == 'push'" in condition
    assert "github.ref == 'refs/heads/main'" in condition
    assert "hashFiles('test_durations.json') != ''" in condition
