"""Tests for ``thor uninstall`` on Termux APT installs.

The phone gets the same menu as desktop: keep data removes only the
package, full uninstall also removes the Thor home, the apt source, and
the signing key. ``pkg``/``dpkg-query`` are faked — no real package is
touched.
"""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import thor_cli.uninstall as un
from thor_cli.steward import STEWARD_APT_TERMUX, steward_uninstall_message


def _args(**overrides):
    base = {"full": False, "gui": False, "data": False, "yes": False, "dry_run": False}
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.fixture
def termux_home(monkeypatch, tmp_path):
    """Fake Thor home + Termux prefix with apt source and signing key."""
    home = tmp_path / ".thor"
    home.mkdir()
    (home / "config.yaml").write_text("model: test\n", encoding="utf-8")
    prefix = tmp_path / "usr"
    source = prefix / "etc/apt/sources.list.d/thor-agent.list"
    key = prefix / "etc/apt/keyrings/thor-agent.asc"
    source.parent.mkdir(parents=True)
    key.parent.mkdir(parents=True)
    source.write_text("deb [signed-by=key] https://example.invalid/apt-stable/ ./\n", encoding="utf-8")
    key.write_text("fake key\n", encoding="utf-8")
    monkeypatch.setenv("PREFIX", str(prefix))
    monkeypatch.setattr(un, "get_thor_home", lambda: home)
    monkeypatch.setattr(un, "uninstall_gateway_service", lambda: False)
    return home, source, key


@pytest.fixture
def fake_pkg(monkeypatch):
    """Fake pkg/dpkg-query; records calls, configurable results."""
    state = {"calls": [], "pkg_rc": 0, "installed": True, "pkg_present": True}

    def fake_which(name):
        if name == "pkg":
            return "/fake/bin/pkg" if state["pkg_present"] else None
        if name == "dpkg-query":
            return "/fake/bin/dpkg-query"
        return None

    def fake_run(cmd, **kwargs):
        state["calls"].append(list(cmd))
        if "dpkg-query" in cmd[0]:
            status = "install ok installed" if state["installed"] else "deinstall ok config-files"
            return subprocess.CompletedProcess(cmd, 0, stdout=status)
        return subprocess.CompletedProcess(cmd, state["pkg_rc"])

    monkeypatch.setattr(un.shutil, "which", fake_which)
    monkeypatch.setattr(un.subprocess, "run", fake_run)
    return state


def _pkg_calls(state):
    return [c for c in state["calls"] if c[0].endswith("/pkg")]


def _feed_input(monkeypatch, answers):
    it = iter(answers)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(it))


def test_keep_data_interactive_removes_package_only(termux_home, fake_pkg, monkeypatch):
    home, source, key = termux_home
    _feed_input(monkeypatch, ["1", "yes"])
    un.run_termux_uninstall(_args())
    assert _pkg_calls(fake_pkg) == [["/fake/bin/pkg", "uninstall", "-y", "thor-agent"]]
    assert home.exists() and source.exists() and key.exists()


def test_full_interactive_removes_everything(termux_home, fake_pkg, monkeypatch):
    home, source, key = termux_home
    _feed_input(monkeypatch, ["2", "yes"])
    un.run_termux_uninstall(_args())
    assert _pkg_calls(fake_pkg) == [["/fake/bin/pkg", "uninstall", "-y", "thor-agent"]]
    assert not home.exists() and not source.exists() and not key.exists()


def test_full_yes_non_interactive(termux_home, fake_pkg):
    home, source, key = termux_home
    un.run_termux_uninstall(_args(full=True, yes=True))
    assert _pkg_calls(fake_pkg)
    assert not home.exists() and not source.exists() and not key.exists()


def test_yes_keeps_data(termux_home, fake_pkg):
    home, source, key = termux_home
    un.run_termux_uninstall(_args(yes=True))
    assert _pkg_calls(fake_pkg)
    assert home.exists() and source.exists() and key.exists()


def test_dry_run_changes_nothing(termux_home, fake_pkg, capsys):
    home, source, key = termux_home
    un.run_termux_uninstall(_args(full=True, dry_run=True))
    assert fake_pkg["calls"] == []
    assert home.exists() and source.exists() and key.exists()
    assert "Dry run" in capsys.readouterr().out


def test_cancel_removes_nothing(termux_home, fake_pkg, monkeypatch):
    home, source, key = termux_home
    _feed_input(monkeypatch, ["3"])
    un.run_termux_uninstall(_args())
    assert _pkg_calls(fake_pkg) == []
    assert home.exists() and source.exists() and key.exists()


def test_missing_pkg_refuses_before_deleting_data(termux_home, fake_pkg):
    home, source, key = termux_home
    fake_pkg["pkg_present"] = False
    with pytest.raises(SystemExit):
        un.run_termux_uninstall(_args(full=True, yes=True))
    assert home.exists() and source.exists() and key.exists()


def test_package_not_installed_refuses_before_deleting_data(termux_home, fake_pkg):
    home, source, key = termux_home
    fake_pkg["installed"] = False
    with pytest.raises(SystemExit):
        un.run_termux_uninstall(_args(full=True, yes=True))
    assert _pkg_calls(fake_pkg) == []
    assert home.exists() and source.exists() and key.exists()


def test_pkg_failure_exits_nonzero(termux_home, fake_pkg):
    fake_pkg["pkg_rc"] = 100
    with pytest.raises(SystemExit) as excinfo:
        un.run_termux_uninstall(_args(yes=True))
    assert excinfo.value.code == 100


def test_run_uninstall_dispatches_to_termux(monkeypatch):
    seen = []
    monkeypatch.setattr(un, "_is_termux_apt_install", lambda: True)
    monkeypatch.setattr(un, "run_termux_uninstall", lambda args: seen.append(args))
    un.run_uninstall(_args(yes=True))
    assert len(seen) == 1


def test_gui_uninstall_on_termux_points_at_thor_uninstall(monkeypatch, capsys):
    monkeypatch.setattr(un, "_is_termux_apt_install", lambda: True)
    un.run_gui_uninstall(_args(yes=True))
    assert "thor uninstall" in capsys.readouterr().out


def test_steward_message_points_at_thor_uninstall():
    message = steward_uninstall_message(STEWARD_APT_TERMUX)
    assert "thor uninstall" in message
    assert "pkg uninstall" not in message
