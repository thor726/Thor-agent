"""Behavioral tests for the state-holder and repair-admission authority."""

import os
from types import SimpleNamespace

import pytest

from persistence.sqlite.state import holders as thor_state_holders


@pytest.mark.platforms("linux")
@pytest.mark.parametrize("identity", ["alias", "different-inode", "different-device"])
def test_foreign_holder_uses_device_and_inode_not_path(
    tmp_path, monkeypatch, identity
):
    """Descriptor identity is authoritative even when /proc spells another path."""
    db_path = tmp_path / "state.db"
    db_path.touch()
    alias_path = tmp_path / "namespace-alias" / "state.db" if identity == "alias" else db_path

    proc_root = tmp_path / "proc"
    for pid in (111, 222):
        (proc_root / str(pid) / "fd").mkdir(parents=True)
    os.symlink(db_path, proc_root / "222" / "fd" / "3")

    # Keep the /proc projection local: patching os globally also intercepts
    # pytest's home guard and pathlib while they inspect these same symlinks.
    projected_os = SimpleNamespace(**vars(os))
    projected_os.getpid = lambda: 111
    monkeypatch.setattr(thor_state_holders, "os", projected_os)
    real_listdir = os.listdir

    def _listdir(path):
        if isinstance(path, str):
            path = path.replace("/proc", str(proc_root))
        return real_listdir(path)

    monkeypatch.setattr(thor_state_holders.os, "listdir", _listdir)

    def _readlink(path):
        if path == "/proc/222/fd/3":
            return str(alias_path)
        return os.readlink(path.replace("/proc", str(proc_root)))

    monkeypatch.setattr(thor_state_holders.os, "readlink", _readlink)
    real_stat = os.stat

    def _stat(path, *args, **kwargs):
        mapped = str(path).replace("/proc", str(proc_root))
        result = real_stat(mapped, *args, **kwargs)
        if str(path) == "/proc/222/fd/3" and identity != "alias":
            values = list(result)
            values[1 if identity == "different-inode" else 2] += 1
            return os.stat_result(values)
        return result

    monkeypatch.setattr(thor_state_holders.os, "stat", _stat)

    assert thor_state_holders.foreign_state_db_holders(db_path) == (
        [(222, str(alias_path))] if identity == "alias" else []
    )


def test_windows_restart_manager_scan_sizes_then_excludes_self(monkeypatch, tmp_path):
    """The rstrtmgr lane sizes on ERROR_MORE_DATA, drops our own pid, and fails closed."""
    import ctypes

    db_path = tmp_path / "state.db"
    db_path.touch()
    (tmp_path / "state.db-wal").touch()
    calls = []

    class _Fn:
        def __init__(self, impl):
            self.impl = impl

        def __call__(self, *args):
            return self.impl(*args)

    def start(session, _flags, _key):
        session._obj.value = 7
        return 0

    def register(_session, count, names, *_rest):
        calls.append(("register", count, sorted(names)))
        return 0

    def get_list(_session, needed, count, apps, _reasons):
        needed._obj.value = 2
        if apps is None:
            return 234  # ERROR_MORE_DATA: sizing call
        apps[0].process.pid = os.getpid()
        apps[1].process.pid = 4242
        count._obj.value = 2
        return 0

    class _Api:
        RmStartSession = _Fn(start)
        RmRegisterResources = _Fn(register)
        RmGetList = _Fn(get_list)
        RmEndSession = _Fn(lambda _session: calls.append("end") or 0)

    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: _Api(), raising=False)

    holders = thor_state_holders._windows_restart_manager_holders(db_path)

    assert [pid for pid, _ in holders] == [4242]
    assert calls[0] == ("register", 2, sorted(str(p) for p in (db_path, tmp_path / "state.db-wal")))
    assert calls[-1] == "end"

    _Api.RmStartSession = _Fn(lambda *_args: 5)
    with pytest.raises(OSError):
        thor_state_holders._windows_restart_manager_holders(db_path)


def _fake_psutil(monkeypatch, procs, files_by_pid):
    """A psutil stub: *procs* is a list of (pid, argv); *files_by_pid* maps pid to paths."""
    open_files_calls = []

    class _FakeProcess:
        def __init__(self, pid):
            self._pid = pid

        def open_files(self):
            open_files_calls.append(self._pid)
            return [SimpleNamespace(path=path) for path in files_by_pid.get(self._pid, [])]

    fake = SimpleNamespace(
        process_iter=lambda attrs: iter(
            SimpleNamespace(info={"pid": pid, "cmdline": list(argv)}) for pid, argv in procs
        ),
        Process=_FakeProcess,
    )
    monkeypatch.setattr(thor_state_holders, "psutil", fake)
    return open_files_calls


def test_psutil_thor_gateway_holders_reads_cmdline_first(tmp_path, monkeypatch):
    """The macOS holder scan finds a Thor gateway holder without enumerating every
    process's open files: only Thor-gateway candidates get an open-files read, and a
    Thor non-gateway, a non-Thor holder, a gateway holding another file, and our own
    pid are all ignored."""
    db_path = tmp_path / "state.db"
    db_path.touch()
    other_db = tmp_path / "other.db"
    other_db.touch()
    own_pid = os.getpid()
    gateway = ["python3", "-m", "thor_cli.main", "gateway", "run"]
    procs = [
        (100, gateway),
        (200, ["python3", "-m", "thor_cli.main", "chat"]),
        (300, ["/usr/bin/other"]),
        (400, gateway),
        (own_pid, gateway),
    ]
    files_by_pid = {
        100: [str(db_path)],
        200: [str(db_path)],
        300: [str(db_path)],
        400: [str(other_db)],
        own_pid: [str(db_path)],
    }
    calls = _fake_psutil(monkeypatch, procs, files_by_pid)

    assert thor_state_holders._psutil_thor_gateway_holders(db_path) == [(100, str(db_path))]
    assert calls == [100, 400]


def test_psutil_thor_gateway_holders_fails_closed(tmp_path, monkeypatch):
    """A scan failure is an unknown holder, never an all-clear — same as the full scan."""
    db_path = tmp_path / "state.db"
    db_path.touch()

    def _boom(attrs):
        raise RuntimeError("libproc exploded")

    monkeypatch.setattr(
        thor_state_holders, "psutil",
        SimpleNamespace(process_iter=_boom, Process=lambda pid: None),
    )
    holders = thor_state_holders._psutil_thor_gateway_holders(db_path)
    assert len(holders) == 1 and holders[0][0] == -1

    monkeypatch.setattr(thor_state_holders, "psutil", None)
    assert thor_state_holders._psutil_thor_gateway_holders(db_path) == [
        (-1, "open-file scan unavailable")
    ]
