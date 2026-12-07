"""The merge-durations job must merge per-slice duration caches.

rc.17i section 2 proved the failure mode: restore returns a single
winner while save is per-shard, so a shard that never wins the restore
race loses its fresh durations and its slow files fall back to the flat
600 s cap. The merge job (new in tests.yml) unions the three slices'
files (max on conflict) into one cache under ``test-durations-merged-``,
which the restore step prefers; per-shard saves stay as fallback and
merge input.

Contract (read from the real ``.github/workflows/tests.yml``):

- a ``merge-durations`` job exists, ``needs == ['test']``, runs on main
  pushes regardless of the test outcome (``always()``), and can never
  fail the run (``continue-on-error: true``),
- the restore step prefers ``test-durations-merged-`` and falls back to
  ``test-durations-``,
- the upload step ships each slice's file as an artifact
  (``test-durations-${{ matrix.slice }}``, retention 1 day) under the
  same guards as the save step,
- the merged save uses ``test-durations-merged-${{ github.run_id }}``
  and only runs when the merge actually wrote a file,
- the per-shard save step is unchanged (same key, same guards).
"""
from pathlib import Path

from ruamel.yaml import YAML

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/tests.yml"
SAVE_STEP = "Save per-file duration cache (main only)"
UPLOAD_STEP = "Upload per-file duration cache (main only)"
MERGE_JOB = "merge-durations"


def _doc():
    return YAML(typ="base").load(WORKFLOW.read_text(encoding="utf-8"))


def _merge_job():
    doc = _doc()
    assert MERGE_JOB in doc["jobs"], sorted(doc["jobs"])
    return doc["jobs"][MERGE_JOB]


def test_merge_job_exists_and_never_fails_the_run():
    job = _merge_job()
    assert job["needs"] == ["test"]
    condition = str(job["if"])
    assert "always()" in condition
    assert "github.event_name == 'push'" in condition
    assert "github.ref == 'refs/heads/main'" in condition
    # YAML(typ="base") keeps scalars as strings (like the save-step
    # contract test), so the boolean reads back as "true", not True.
    assert str(job.get("continue-on-error")) == "true"


def test_restore_prefers_merged_cache_then_per_shard():
    doc = _doc()
    steps = doc["jobs"]["test"]["steps"]
    step = next(s for s in steps if s.get("uses", "").startswith("actions/cache/restore@"))
    keys = str(step["with"]["restore-keys"]).split()
    assert keys == ["test-durations-merged-", "test-durations-"]


def test_upload_step_ships_each_slice_file():
    doc = _doc()
    steps = doc["jobs"]["test"]["steps"]
    step = next(s for s in steps if s.get("name") == UPLOAD_STEP)
    assert step["uses"].startswith("actions/upload-artifact@")
    assert step["with"]["name"] == "test-durations-${{ matrix.slice }}"
    assert step["with"]["path"] == "test_durations.json"
    assert str(step["with"]["retention-days"]) == "1"
    condition = str(step["if"])
    assert "always()" in condition
    assert "github.event_name == 'push'" in condition
    assert "github.ref == 'refs/heads/main'" in condition
    assert "hashFiles('test_durations.json') != ''" in condition


def test_merged_save_uses_merged_key_and_merge_outcome_guard():
    job = _merge_job()
    step = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/cache/save@"))
    assert step["with"]["key"] == "test-durations-merged-${{ github.run_id }}"
    assert step["with"]["path"] == "test_durations.json"
    assert "steps.merge.outcome == 'success'" in str(step["if"])


def test_per_shard_save_unchanged():
    doc = _doc()
    steps = doc["jobs"]["test"]["steps"]
    step = next(s for s in steps if s.get("name") == SAVE_STEP)
    assert step["with"]["key"] == "test-durations-${{ github.run_id }}-${{ matrix.slice }}"
    condition = str(step["if"])
    assert "always()" in condition
    assert "github.event_name == 'push'" in condition
    assert "github.ref == 'refs/heads/main'" in condition
    assert "hashFiles('test_durations.json') != ''" in condition
