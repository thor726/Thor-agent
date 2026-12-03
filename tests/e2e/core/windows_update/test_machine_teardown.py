"""Teardown kill/ownership invariants (rc.11): an unreadable environ must not
hide a process, and a kill pass must verify its survivors.

Host-agnostic: fake psutil processes via a monkeypatched ``process_iter`` —
no Windows, no real processes — so the file carries ``platforms("windows",
"linux")`` + ``integration`` and the Windows install + update E2E workflow
selects it like every other file in this suite (the crash-oracle test enforces
that); it runs wherever the suite is selected.
"""

from __future__ import annotations

import os
import shutil
import time as time_mod
from types import SimpleNamespace

import psutil
import pytest
import utils

import tests.e2e.core.windows_update._machine as machine_mod
from tests.e2e.core.windows_update._machine import Machine

pytestmark = [pytest.mark.platforms("windows", "linux"), pytest.mark.integration]


class _FakeProc:
    def __init__(self, pid, *, environ=None, exe="", cwd="", cmdline=(), create_time=0.0):
        self.pid = pid
        self._environ = environ
        self._exe = exe
        self._cwd = cwd
        self._cmdline = list(cmdline)
        self._create_time = create_time
        self.killed = False

    def create_time(self):
        return self._create_time

    def environ(self):
        if self._environ is None:
            raise psutil.AccessDenied(self.pid)
        return self._environ

    def exe(self):
        return self._exe

    def cwd(self):
        return self._cwd

    def cmdline(self):
        return self._cmdline

    def kill(self):
        self.killed = True


def _machine(tmp_path):
    # started=0.0: every fake proc is newer than the machine, so none is skipped
    # as pre-dating it; pids are far from this process's own.
    return Machine(root=tmp_path / "root", profile_name="thor-e2e-test",
                   base_url="http://127.0.0.1:9", started=0.0)


def test_unreadable_environ_does_not_hide_a_process_matching_by_argv(tmp_path, monkeypatch):
    """rc.10 leftover pid 6384: one try-block wrapped ``environ()`` + ``cwd`` +
    ``cmdline``, so an ``AccessDenied`` from ``environ()`` skipped the process
    entirely — a gateway whose environ cannot be read never reached the kill
    pass, however clearly its argv named the machine."""
    m = _machine(tmp_path)
    procs = [
        _FakeProc(100001, environ=None,
                  cmdline=["python.exe", "gateway", "run", "--profile", str(m.profile)]),
        _FakeProc(100002, environ={"THOR_HOME": str(m.thor_home)}, cmdline=["python.exe"]),
        _FakeProc(100003, environ={"THOR_HOME": "C:\\other"}, cmdline=["notepad.exe"]),
    ]
    monkeypatch.setattr(psutil, "process_iter", lambda: iter(procs))
    assert m.owned_processes() == [procs[0], procs[1]]


def _patch_taskkill(monkeypatch):
    """Record taskkill calls; ``time.sleep`` becomes a no-op so the verify
    passes cost the test nothing."""
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(machine_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(machine_mod, "time", SimpleNamespace(time=time_mod.time, sleep=lambda s: None))
    return calls


def test_kill_owned_retries_a_survivor_by_pid_without_tree_flag(tmp_path, monkeypatch):
    """A detached restart-watcher respawn survives the first pass: the re-scan
    must kill it by PID (no ``/T`` — its tree is not the one the first pass
    saw), and keep retrying while it is still there."""
    m = _machine(tmp_path)
    proc = _FakeProc(100001, environ={"THOR_HOME": str(m.thor_home)}, cmdline=["python.exe"])
    monkeypatch.setattr(psutil, "process_iter", lambda: iter([proc]))
    monkeypatch.setattr(machine_mod, "kill_tree", lambda procs: [p.kill() for p in procs])
    calls = _patch_taskkill(monkeypatch)

    m.kill_owned()

    assert proc.killed
    assert calls == [["taskkill", "/PID", "100001", "/F"]] * 3


def test_kill_owned_stops_when_the_rescan_is_empty(tmp_path, monkeypatch):
    """The verify pass is a check, not a fixed delay: no survivors, no retry kills."""
    m = _machine(tmp_path)
    proc = _FakeProc(100001, environ={"THOR_HOME": str(m.thor_home)}, cmdline=["python.exe"])
    state = {"alive": True}
    monkeypatch.setattr(psutil, "process_iter",
                        lambda: iter([proc]) if state["alive"] else iter([]))

    def kill(procs):
        for p in procs:
            p.kill()
            state["alive"] = False

    monkeypatch.setattr(machine_mod, "kill_tree", kill)
    calls = _patch_taskkill(monkeypatch)

    m.kill_owned()

    assert proc.killed
    assert calls == []


def test_remove_tree_stops_retrying_a_locked_tree_at_its_deadline(tmp_path, monkeypatch):
    """rc.12 run 47161995973, job 144452235577: test_damaged_checkout.py passed all
    3 tests but was SIGKILL'd at its 5400 s cap with its profile and serve.git
    still on disk — teardown never finished. ``_remove_tree`` retried a locked
    tree 5 times from scratch, each attempt a full walk of a whole install; with
    a file held by a just-killed process that is minutes per attempt and no
    deadline. A locked tree must stop retrying at its deadline and report the
    leftover instead of eating the file's remaining budget."""
    target = tmp_path / "thor-e2e-test"
    target.mkdir()
    (target / "locked.txt").write_text("x", encoding="utf-8")
    calls: list[str] = []

    def locked(_path):
        calls.append("rmtree")
        raise OSError("file is locked by another process")

    monkeypatch.setattr(utils, "rmtree_readonly", locked)
    # Fake clock: monotonic jumps past the deadline after the first attempt and
    # sleep is free — the bound is proven without waiting on a real clock.
    ticks = {"n": 0}

    def monotonic():
        ticks["n"] += 1
        return 1000.0 * ticks["n"]

    monkeypatch.setattr(machine_mod, "time",
                        SimpleNamespace(monotonic=monotonic, sleep=lambda s: None))

    note = machine_mod._remove_tree(target, deadline_s=5.0)

    assert note is not None and "locked" in note
    assert len(calls) == 1


def test_remove_tree_still_deletes_a_healthy_tree(tmp_path, monkeypatch):
    """The deadline must not change the healthy path: a tree that deletes
    cleanly still returns None (no leftover note)."""
    target = tmp_path / "thor-e2e-test"
    (target / "sub").mkdir(parents=True)
    (target / "sub" / "f.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(utils, "rmtree_readonly", lambda _path: shutil.rmtree(target))

    assert machine_mod._remove_tree(target) is None
    assert not target.exists()
