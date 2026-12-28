"""Saved-state compatibility preflight: ``thor update`` refuses a target that cannot read a
profile's saved state, before anything moves; dead profile links are skipped and named;
``--check-state-compat`` reports read-only as JSON (exit 4 when blocked)."""
import hashlib
import json
import os
import sqlite3
import subprocess
from contextlib import closing
from types import SimpleNamespace

import pytest

from persistence.core.state_compat import (
    FEATURE_MARKER_PREFIX,
    STATE_FEATURES,
    WRITER_KEY,
    release_for,
)
from persistence.sqlite.state.common import SCHEMA_VERSION
from thor_cli import update_state_compat as compat


def _git(root, *args):
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()


@pytest.fixture
def profile_env(tmp_path, monkeypatch):
    """Default home + profiles root under tmp_path, wired the way the scan resolves them."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "profiles").mkdir()
    monkeypatch.setenv("THOR_HOME", str(home))
    monkeypatch.setattr("thor_cli.profiles._get_default_thor_home", lambda: home)
    monkeypatch.setattr("thor_cli.profiles._get_profiles_root", lambda: home / "profiles")
    return home


def _store(home, *, markers=(), writer="valid", schema=SCHEMA_VERSION):
    home.mkdir(parents=True, exist_ok=True)
    db = home / "state.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
        conn.execute("INSERT INTO schema_version VALUES (?)", (schema,))
        conn.execute("CREATE TABLE state_meta (key TEXT PRIMARY KEY, value TEXT)")
        for name in markers:
            conn.execute("INSERT INTO state_meta VALUES (?, '1')",
                         (FEATURE_MARKER_PREFIX + name,))
        if writer == "valid":
            record = release_for(schema, STATE_FEATURES).to_record()
            conn.execute("INSERT INTO state_meta VALUES (?, ?)",
                         (WRITER_KEY, json.dumps(record, sort_keys=True)))
        elif writer is not None:
            conn.execute("INSERT INTO state_meta VALUES (?, ?)", (WRITER_KEY, writer))
        conn.commit()
    return db


def _target_repo(tmp_path, *, features=None, schema=SCHEMA_VERSION, with_compat=True):
    root = tmp_path / "checkout"
    root.mkdir()
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "t@example.invalid")
    _git(root, "config", "user.name", "T")
    if with_compat:
        core = root / "persistence" / "core"
        core.mkdir(parents=True)
        names = ", ".join(repr(n) for n in sorted(features if features is not None
                                                   else STATE_FEATURES))
        (core / "state_compat.py").write_text(f"STATE_FEATURES = frozenset({{{names}}})\n")
    common = root / "persistence" / "sqlite" / "state"
    common.mkdir(parents=True)
    (common / "common.py").write_text(f"SCHEMA_VERSION = {schema}\n")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "target")
    return root


def test_compatible_state_passes_running_build_and_git_target(profile_env, tmp_path):
    _store(profile_env, markers=["worker_execution"])
    sibling = profile_env / "profiles" / "coder"
    _store(sibling)
    report = compat.check_state_compat_for_running_build()
    assert report.compatible and report.stop_class is None
    assert {p.profile for p in report.profiles} == {"default", "coder"}
    repo = _target_repo(tmp_path)
    report = compat.check_state_compat_for_git_ref(["git"], repo, "HEAD")
    assert report.compatible
    assert compat.state_compat_refusal(report, target_label="HEAD") is None


def test_absent_state_db_is_compatible_and_never_created(profile_env):
    report = compat.check_state_compat_for_running_build()
    assert report.compatible
    assert not (profile_env / "state.db").exists()


def test_unknown_marker_blocks_before_any_mutation(profile_env, tmp_path, monkeypatch, capsys):
    from thor_cli import main as thor_main
    from thor_cli import update_cmd

    _store(profile_env, markers=["future_feature"], schema=SCHEMA_VERSION + 1)
    repo = _target_repo(tmp_path)
    head = _git(repo, "rev-parse", "HEAD")
    monkeypatch.setattr(update_cmd._commit, "preflight_refusal", lambda *a, **k: None)
    monkeypatch.setattr(thor_main, "PROJECT_ROOT", repo)
    with pytest.raises(SystemExit) as stopped:
        update_cmd._refuse_before_commit_point(["git"], "HEAD", None)
    assert stopped.value.code == 1 and _git(repo, "rev-parse", "HEAD") == head
    out = capsys.readouterr().out
    assert "future_feature" in out and "No update was applied" in out
    report = compat.check_state_compat_for_git_ref(["git"], repo, "HEAD")
    assert not report.compatible and report.stop_class == "incompatible_saved_state"
    assert report.profiles[0].blocking_features == ("future_feature",)


def test_pre_state_compat_target_passes_without_markers_and_blocks_with(profile_env, tmp_path):
    repo = _target_repo(tmp_path, with_compat=False)
    _store(profile_env)
    assert compat.check_state_compat_for_git_ref(["git"], repo, "HEAD").compatible
    with closing(sqlite3.connect(profile_env / "state.db")) as conn:
        conn.execute("INSERT INTO state_meta VALUES (?, '1')",
                     (FEATURE_MARKER_PREFIX + "worker_execution",))
        conn.commit()
    report = compat.check_state_compat_for_git_ref(["git"], repo, "HEAD")
    assert not report.compatible and report.stop_class == "incompatible_saved_state"


@pytest.mark.parametrize("writer", ["not json", '{"version": 1}', "[]"])
def test_unreadable_writer_stamp_fails_closed(profile_env, writer):
    _store(profile_env, writer=writer)
    report = compat.check_state_compat_for_running_build()
    assert not report.compatible and report.stop_class == "state_compat_unverified"
    assert WRITER_KEY in report.profiles[0].reason


def test_corrupt_and_symlink_stores_fail_closed(profile_env):
    (profile_env / "state.db").write_bytes(b"this is not a sqlite database" * 8)
    report = compat.check_state_compat_for_running_build()
    assert not report.compatible and report.stop_class == "state_compat_unverified"

    (profile_env / "state.db").unlink()
    real = profile_env / "elsewhere.db"
    _store(profile_env / "real-home")
    os.replace(profile_env / "real-home" / "state.db", real)
    os.symlink(real, profile_env / "state.db")
    report = compat.check_state_compat_for_running_build()
    assert not report.compatible and "symlink" in report.profiles[0].reason


def test_dead_profile_link_is_skipped_named_and_never_blocks(profile_env, capsys):
    _store(profile_env)
    os.symlink(profile_env / "gone-drive", profile_env / "profiles" / "ghost")
    report = compat.check_state_compat_for_running_build()
    assert report.compatible
    assert [s.profile for s in report.skipped_profiles] == ["ghost"]
    assert report.to_dict()["skipped_profiles"][0]["profile"] == "ghost"
    compat.warn_skipped_profiles(report.skipped_profiles)
    out = capsys.readouterr().out
    assert "Skipped profile ghost" in out and "gone-drive" in out


def test_check_state_compat_json_exit_codes_and_no_mutation(profile_env, capsys):
    db = _store(profile_env, markers=["future_feature"], schema=SCHEMA_VERSION + 1)
    os.symlink(profile_env / "gone", profile_env / "profiles" / "ghost")
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    with pytest.raises(SystemExit) as stopped:
        compat.run_check_state_compat(SimpleNamespace(set_channel=None, install_id=False))
    assert stopped.value.code == compat.STATE_COMPAT_BLOCKED_EXIT == 4
    captured = capsys.readouterr()
    payload = json.loads(captured.out)  # stdout stays valid JSON
    assert payload["compatible"] is False
    assert payload["skipped_profiles"][0]["profile"] == "ghost"
    assert "Skipped profile ghost" in captured.err
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before

    with pytest.raises(SystemExit) as conflict:
        compat.run_check_state_compat(SimpleNamespace(set_channel="stable", install_id=False))
    assert conflict.value.code == 2


def test_check_state_compat_compatible_exits_zero(profile_env, capsys):
    _store(profile_env)
    compat.run_check_state_compat(SimpleNamespace(set_channel=None, install_id=False))
    assert json.loads(capsys.readouterr().out)["compatible"] is True


def test_zip_tree_target_refusal(profile_env, tmp_path):
    _store(profile_env, markers=["future_feature"], schema=SCHEMA_VERSION + 1)
    tree = tmp_path / "extracted"
    (tree / "persistence" / "core").mkdir(parents=True)
    (tree / "persistence" / "sqlite" / "state").mkdir(parents=True)
    names = ", ".join(repr(n) for n in sorted(STATE_FEATURES))
    (tree / "persistence" / "core" / "state_compat.py").write_text(
        f"STATE_FEATURES = frozenset({{{names}}})\n")
    (tree / "persistence" / "sqlite" / "state" / "common.py").write_text(
        f"SCHEMA_VERSION = {SCHEMA_VERSION}\n")
    report = compat.check_state_compat_for_tree(tree)
    refusal = compat.state_compat_refusal(report, target_label="zip")
    assert refusal is not None and refusal[0] == "incompatible_saved_state"
    assert "future_feature" in refusal[1]


def test_parse_target_release_rejects_non_literal_and_matches_running_build():
    root = compat.Path(__file__).resolve().parents[2]
    release, err = compat.parse_target_release(
        (root / "persistence/core/state_compat.py").read_bytes(),
        (root / "persistence/sqlite/state/common.py").read_bytes())
    assert err is None and release is not None
    assert release.features == STATE_FEATURES and release.schema_version == SCHEMA_VERSION
    release, err = compat.parse_target_release(
        b"STATE_FEATURES = frozenset(__import__('os').listdir())\n", b"SCHEMA_VERSION = 1\n")
    assert release is None and err is not None


def test_writer_stamp_written_on_store_open_and_never_stamped_down(tmp_path):
    from persistence.sqlite.state.session_db import SessionDB

    home = tmp_path / "home"
    home.mkdir()
    with closing(SessionDB(home / "state.db")) as db:
        row = db._conn.execute(
            "SELECT value FROM state_meta WHERE key = ?", (WRITER_KEY,)).fetchone()
    assert row is not None
    record = json.loads(row[0])
    assert record["schema_version"] == SCHEMA_VERSION
    assert set(record["features"]) == set(STATE_FEATURES)

    newer = release_for(SCHEMA_VERSION + 5, STATE_FEATURES).to_record()
    with closing(sqlite3.connect(home / "state.db")) as conn:
        conn.execute("UPDATE state_meta SET value = ? WHERE key = ?",
                     (json.dumps(newer, sort_keys=True), WRITER_KEY))
        conn.commit()
    with closing(SessionDB(home / "state.db")) as db:
        row = db._conn.execute(
            "SELECT value FROM state_meta WHERE key = ?", (WRITER_KEY,)).fetchone()
    assert json.loads(row[0])["schema_version"] == SCHEMA_VERSION + 5
