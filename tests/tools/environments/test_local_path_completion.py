"""Terminal-subshell PATH completion in ``tools/environments/local.py``.

A backend started by a non-interactive SSH session, systemd or a GUI launcher
inherits a PATH without ``~/.local/bin`` (only the login shell adds it), so CLIs
installed there were ``command not found`` from the terminal tool (#111778).
"""

import os
import sys

import pytest

from tools.environments import local as local_mod
from tools.environments.local import _append_missing_sane_path_entries, _make_run_env

pytestmark = pytest.mark.platforms("posix")  # POSIX PATH completion only


def test_existing_user_local_bin_appended_after_inherited_entries(monkeypatch, tmp_path):
    local_bin = tmp_path / ".local" / "bin"
    local_bin.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(local_mod, "_git_bash_bin_dirs", list)
    monkeypatch.setattr(local_mod, "_managed_runtime_path_entries", list)
    monkeypatch.setattr(local_mod, "_resolve_thor_bin_dir", lambda: None)

    entries = _make_run_env({})["PATH"].split(os.pathsep)

    assert entries[:2] == ["/usr/bin", "/bin"]
    assert entries.count(str(local_bin)) == 1
    # Already on PATH: position kept, no duplicate appended.
    already = _append_missing_sane_path_entries(f"{local_bin}:/usr/bin").split(":")
    assert already[0] == str(local_bin) and already.count(str(local_bin)) == 1


def test_missing_user_local_bin_not_appended(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(local_mod, "_managed_runtime_path_entries", list)

    assert ".local" not in _append_missing_sane_path_entries("/usr/bin:/bin")


def test_bound_local_client_env_keeps_client_path_first(monkeypatch, tmp_path):
    """A session whose shell client sent its own PATH runs its tools with the
    client's toolchain first: the thor install dir is not prepended over it
    (``agent.session_client_env.toolchain_environ``: a local client's toolchain
    replaces the gateway's). Regression for the two
    ``tests/gateway/test_session_client_env.py`` PATH assertions."""
    from agent.session_client_env import client_env_scope

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/daemon/bin:/usr/bin:/bin")
    monkeypatch.setattr(local_mod, "_THOR_BIN_DIR", "/opt/thor/bin")
    monkeypatch.setattr(local_mod, "_git_bash_bin_dirs", list)
    monkeypatch.setattr(local_mod, "_managed_runtime_path_entries", list)
    with client_env_scope({"PATH": "/client/bin", "GEM_HOME": "/a"}, local=True):
        env = _make_run_env({})
    assert env["PATH"].split(os.pathsep)[0] == "/client/bin"
    assert env["GEM_HOME"] == "/a"


def test_bound_remote_client_env_keeps_gateway_path_first(monkeypatch, tmp_path):
    """A client the gateway could not prove local keeps the gateway's PATH:
    the thor install dir is not prepended over it either — the session runs
    with the gateway's own toolchain, not the daemon venv's."""
    from agent.session_client_env import client_env_scope

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/daemon/bin:/usr/bin:/bin")
    monkeypatch.setattr(local_mod, "_THOR_BIN_DIR", "/opt/thor/bin")
    monkeypatch.setattr(local_mod, "_git_bash_bin_dirs", list)
    monkeypatch.setattr(local_mod, "_managed_runtime_path_entries", list)
    with client_env_scope({"PATH": "/client/bin", "NVM_DIR": "/client/nvm"}, local=False):
        entries = _make_run_env({})["PATH"].split(os.pathsep)
    assert entries[0] == "/daemon/bin"
