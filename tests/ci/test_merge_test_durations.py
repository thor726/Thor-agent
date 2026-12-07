"""Unit tests for scripts.merge_test_durations (rc.17 root-cause fix)."""
import json
from pathlib import Path

import pytest

from scripts.merge_test_durations import load_durations_file, main, merge_durations, write_atomic


def _write_input(base: Path, name: str, data: dict) -> Path:
    d = base / name
    d.mkdir()
    p = d / "test_durations.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


def test_merge_takes_max_on_conflict(tmp_path):
    _write_input(tmp_path, "test-durations-1", {"a.py": 10.0, "b.py": 5.0})
    _write_input(tmp_path, "test-durations-2", {"a.py": 3.0, "c.py": 7.0})
    merged, per_input = merge_durations(tmp_path)
    assert merged == {"a.py": 10.0, "b.py": 5.0, "c.py": 7.0}
    assert per_input == [("test-durations-1", 2), ("test-durations-2", 2)]


def test_merge_empty_dir_returns_empty(tmp_path):
    merged, per_input = merge_durations(tmp_path)
    assert merged == {}
    assert per_input == []


def test_merge_corrupt_input_raises_with_path(tmp_path):
    bad = tmp_path / "test-durations-1"
    bad.mkdir()
    p = bad / "test_durations.json"
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="test-durations-1"):
        merge_durations(tmp_path)


def test_merge_rejects_negative_value(tmp_path):
    _write_input(tmp_path, "test-durations-1", {"a.py": -1})
    with pytest.raises(ValueError):
        merge_durations(tmp_path)


def test_merge_rejects_bool_value(tmp_path):
    _write_input(tmp_path, "test-durations-1", {"a.py": True})
    with pytest.raises(ValueError):
        merge_durations(tmp_path)


def test_merge_rejects_non_object_top_level(tmp_path):
    bad = tmp_path / "test-durations-1"
    bad.mkdir()
    (bad / "test_durations.json").write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ValueError):
        merge_durations(tmp_path)


def test_load_durations_file_round_trips(tmp_path):
    p = _write_input(tmp_path, "test-durations-1", {"a.py": 10, "b.py": 2.5})
    assert load_durations_file(p) == {"a.py": 10.0, "b.py": 2.5}


def test_main_writes_merged_file_and_reports_counts(tmp_path, capsys):
    _write_input(tmp_path, "test-durations-1", {"a.py": 10})
    _write_input(tmp_path, "test-durations-2", {"a.py": 3, "b.py": 4})
    out = tmp_path / "merged.json"
    assert main([str(tmp_path), str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8")) == {"a.py": 10.0, "b.py": 4.0}
    assert "merged 2 entries from 2 inputs" in capsys.readouterr().out


def test_main_empty_dir_exits_zero_without_output(tmp_path, capsys):
    out = tmp_path / "merged.json"
    assert main([str(tmp_path), str(out)]) == 0
    assert not out.exists()
    assert "nothing to merge" in capsys.readouterr().out


def test_main_corrupt_input_exits_one_without_output(tmp_path):
    bad = tmp_path / "test-durations-1"
    bad.mkdir()
    (bad / "test_durations.json").write_text("[1, 2]", encoding="utf-8")
    out = tmp_path / "merged.json"
    assert main([str(tmp_path), str(out)]) == 1
    assert not out.exists()


def test_main_wrong_arg_count_exits_two(tmp_path, capsys):
    assert main([]) == 2
    assert "usage:" in capsys.readouterr().err


def test_write_atomic_leaves_no_partial_file_on_failure(tmp_path):
    missing_parent = tmp_path / "missing-dir"
    with pytest.raises(OSError):
        write_atomic(missing_parent / "merged.json", {"a.py": 1.0})
    assert not (tmp_path / "merged.json").exists()
    assert not missing_parent.exists()
