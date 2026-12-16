"""Service consent through real config/discovery/install; only OS peers are fake."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

import pytest

from thor_cli import config as config_api
from thor_cli import gateway
from thor_cli import gateway_setup_service as setup_service


@pytest.fixture
def supervisor(tmp_path, monkeypatch):
    # The installer intentionally rejects /tmp profiles. A disposable RAM-backed
    # home exercises that real guard without disabling it or touching user state.
    with tempfile.TemporaryDirectory(prefix="thor-choice-", dir="/dev/shm") as directory:
        home = Path(directory)
        profile = home / "profile"
        profile.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("THOR_HOME", str(profile))
        runtime = home / "run"
        runtime.mkdir()
        (runtime / "bus").touch()
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
        monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        calls = tmp_path / "calls.jsonl"
        state = tmp_path / "active"
        for name in ("systemctl", "loginctl", "sudo"):
            exe = bin_dir / name
            exe.write_text(
                f"#!{sys.executable}\n"
                "import json, os, pathlib, sys\n"
                f"calls = pathlib.Path({str(calls)!r})\n"
                "with calls.open('a') as stream: stream.write(json.dumps([pathlib.Path(sys.argv[0]).name, *sys.argv[1:]]) + '\\n')\n"
                f"active = pathlib.Path({str(state)!r})\n"
                "args = sys.argv[1:]\n"
                "enabled = active.with_name('enabled')\n"
                "if 'enable' in args and os.getenv('CHOICE_FAIL'): sys.exit(1)\n"
                "if 'disable' in args and os.getenv('DISABLE_FAIL'): sys.exit(1)\n"
                "if 'enable' in args: enabled.touch()\n"
                "if 'disable' in args: enabled.unlink(missing_ok=True)\n"
                "if 'is-enabled' in args:\n"
                "    print('enabled' if enabled.exists() else 'disabled')\n"
                "    sys.exit(0 if enabled.exists() else 1)\n"
                "if 'start' in args: active.touch()\n"
                "if 'is-active' in args: print('active' if active.exists() else 'inactive')\n"
                "elif 'show-user' in args: print('yes')\n"
                "elif 'show' in args: print('LoadState=not-found')\n"
                "elif 'is-system-running' in args: print('running')\n",
                encoding="utf-8",
            )
            exe.chmod(0o700)
        monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
        # Inject the owned executable at the OS command boundary, retaining the
        # live-system guard (which correctly blocks a command named systemctl).
        peer = bin_dir / "supervisor-peer"
        peer.write_bytes((bin_dir / "systemctl").read_bytes())
        peer.chmod(0o700)
        monkeypatch.setattr(gateway, "_systemctl_cmd", lambda system=False: [str(peer)])
        yield profile, calls


def _operations(calls):
    return [json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []


@pytest.mark.platforms("linux")
@pytest.mark.parametrize("choice", [None, "decline", "install"])
@pytest.mark.parametrize("installed", [False, True])
def test_import_and_ordinary_setup_never_authorize_install(supervisor, choice, installed):
    profile, calls = supervisor
    config_api.save_config({"gateway": {"service_install_choice": choice}})
    if installed:
        unit = gateway.get_systemd_unit_path()
        unit.parent.mkdir(parents=True)
        unit.write_text(gateway.generate_systemd_unit(), encoding="utf-8")
    before = (profile / "config.yaml").read_bytes()
    assert setup_service.ensure_gateway_service() is installed
    assert setup_service.ensure_gateway_service(interactive=True) is installed
    assert setup_service.ensure_gateway_service(context="import", install=True) is installed
    from thor_cli.backup import _revive_gateway_after_import
    _revive_gateway_after_import(profile)
    assert gateway.get_systemd_unit_path().exists() is installed
    forbidden = {"enable", "enable-linger", "daemon-reload"}
    if not installed:
        forbidden.add("start")
    assert not any(set(op) & forbidden for op in _operations(calls))
    assert (profile / "config.yaml").read_bytes() == before


@pytest.mark.platforms("linux")
@pytest.mark.parametrize("answer, fail", [(False, False), (True, False), (True, True)])
def test_explicit_setup_consent_is_durable_only_after_success(supervisor, monkeypatch, answer, fail):
    _profile, calls = supervisor
    config_api.save_config({"gateway": {"service_install_choice": None}, "custom": "keep"})
    prompts = []
    monkeypatch.setattr(gateway, "prompt_yes_no", lambda *args: prompts.append(args) or answer)
    stream = io.StringIO()
    stream.isatty = lambda: True
    monkeypatch.setattr(sys, "stdin", stream)
    if fail:
        monkeypatch.setenv("CHOICE_FAIL", "1")
    config = config_api.load_config()
    result = setup_service.ensure_gateway_service(interactive=True, config=config)
    expected = None if fail else ("install" if answer else "decline")
    assert config_api.load_config()["gateway"]["service_install_choice"] == expected
    assert config["gateway"]["service_install_choice"] == expected
    assert config_api.load_config()["custom"] == "keep"
    assert result is (answer and not fail)
    assert len(prompts) == 1
    if not fail:
        setup_service.ensure_gateway_service(interactive=True)
        assert len(prompts) == 1
    if not answer:
        assert not gateway.get_systemd_unit_path().exists()
        assert not any(set(op) & {"enable", "enable-linger", "start", "daemon-reload"} for op in _operations(calls))


@pytest.mark.platforms("linux")
@pytest.mark.parametrize("start_now", [False, True])
@pytest.mark.parametrize("consent", [False, True])
def test_wizard_service_choice_controls_installation(supervisor, monkeypatch, start_now, consent):
    _profile, _calls = supervisor
    config_api.save_config({"gateway": {"service_install_choice": None}})
    stream = io.StringIO()
    stream.isatty = lambda: True
    monkeypatch.setattr(sys, "stdin", stream)
    answers = iter([start_now, consent])
    monkeypatch.setattr(gateway, "prompt_yes_no", lambda *args: next(answers))
    monkeypatch.setattr(gateway, "prompt_choice", lambda *args, **kwargs: 0)
    spawned = []
    # Popen is the unmanaged process boundary; no real gateway is launched.
    original_popen = gateway.subprocess.Popen

    def popen(argv, *args, **kwargs):
        if "thor_cli.main" in argv:
            spawned.append((argv, kwargs))
            return None
        return original_popen(argv, *args, **kwargs)

    monkeypatch.setattr(gateway.subprocess, "Popen", popen)
    setup_service._wizard_install_service("systemd")
    assert gateway.get_systemd_unit_path().exists() is consent
    assert bool(spawned) is (start_now and not consent)
    assert config_api.load_config()["gateway"]["service_install_choice"] == ("install" if consent else "decline")
    if spawned:
        assert "--replace" not in spawned[0][0]


@pytest.mark.platforms("linux")
@pytest.mark.parametrize("fail", [False, True])
def test_explicit_install_records_only_completed_install(supervisor, monkeypatch, fail):
    from argparse import Namespace
    import subprocess

    config_api.save_config({"gateway": {"service_install_choice": "decline"}})
    if fail:
        monkeypatch.setenv("CHOICE_FAIL", "1")
    args = Namespace(start_now=False, start_on_login=True)
    if fail:
        with pytest.raises(subprocess.CalledProcessError):
            gateway._cmd_install(args)
    else:
        gateway._cmd_install(args)
    assert config_api.load_config()["gateway"]["service_install_choice"] == ("decline" if fail else "install")


@pytest.mark.platforms("linux")
def test_wizard_start_does_not_spawn_over_reserved_owner(supervisor, monkeypatch):
    from gateway.runtime_ownership import ProfileOwnership
    profile, _calls = supervisor
    profile.chmod(0o700)
    config_api.save_config({"gateway": {"service_install_choice": "decline"}})
    stream = io.StringIO()
    stream.isatty = lambda: True
    monkeypatch.setattr(sys, "stdin", stream)
    monkeypatch.setattr(gateway, "prompt_yes_no", lambda *args: True)
    spawned = []
    original = gateway.subprocess.Popen
    def boundary(argv, *args, **kwargs):
        if "thor_cli.main" in argv:
            spawned.append(argv)
            return None
        return original(argv, *args, **kwargs)
    monkeypatch.setattr(gateway.subprocess, "Popen", boundary)
    owner = ProfileOwnership()
    owner.reserve([profile])
    try:
        setup_service._wizard_install_service("systemd")
        assert not spawned
    finally:
        owner.close()


def _parse(argv, cmd_gateway):
    import argparse
    from thor_cli.subcommands.gateway import build_gateway_parser

    parser = argparse.ArgumentParser()
    build_gateway_parser(parser.add_subparsers(dest="command"), cmd_gateway=cmd_gateway,
                         cmd_proxy=None, cmd_gateway_enroll=None)
    return parser.parse_args(argv)


def _tty(monkeypatch):
    stream = io.StringIO()
    stream.isatty = lambda: True
    monkeypatch.setattr(sys, "stdin", stream)


@pytest.mark.platforms("linux")
@pytest.mark.parametrize("choice, answer, fail", [
    ("decline", True, False), (None, False, False), (None, True, True), ("install", True, True)])
def test_installer_step_after_setup_honours_the_recorded_choice(supervisor, monkeypatch, choice, answer, fail):
    """install.sh/install.ps1 run ``gateway install --if-missing`` after setup. A decline recorded
    there installs nothing and stays recorded; an unanswered question is asked once, No writes no
    unit, and a Yes (fresh or saved) whose install fails exits 1."""
    from argparse import Namespace

    _profile, calls = supervisor
    config_api.save_config({"gateway": {"service_install_choice": choice}})
    if fail:
        monkeypatch.setenv("CHOICE_FAIL", "1")
    prompts = []
    monkeypatch.setattr(gateway, "prompt_yes_no", lambda *args: prompts.append(args) or answer)
    _tty(monkeypatch)
    args = Namespace(if_missing=True, force=False, system=False, run_as_user=None,
                     start_now=None, start_on_login=None)
    if fail:
        with pytest.raises(SystemExit) as exc:
            gateway._cmd_install(args)
        assert exc.value.code == 1
        assert config_api.load_config()["gateway"]["service_install_choice"] == choice
        return
    gateway._cmd_install(args)
    assert not gateway.get_systemd_unit_path().exists()
    assert not any(set(op) & {"enable", "start", "daemon-reload"} for op in _operations(calls))
    assert config_api.load_config()["gateway"]["service_install_choice"] == "decline"
    assert len(prompts) == (1 if choice is None else 0)


@pytest.mark.platforms("linux")
@pytest.mark.parametrize("answer", [False, True])
def test_installer_step_prompt_defaults_to_no_and_yes_installs(supervisor, monkeypatch, answer):
    """Thor is opt-in only: the consent question defaults to No, so Enter records a decline and
    installs nothing; an explicit Yes installs the service and records the choice."""
    from argparse import Namespace

    config_api.save_config({"gateway": {"service_install_choice": None}})
    prompts = []

    def prompt(question, default):
        prompts.append((question, default))
        return answer

    monkeypatch.setattr(gateway, "prompt_yes_no", prompt)
    _tty(monkeypatch)
    gateway._cmd_install(Namespace(if_missing=True, force=False, system=False, run_as_user=None,
                                   start_now=None, start_on_login=None))
    assert prompts == [(setup_service.SERVICE_INSTALL_QUESTION, False)]
    assert gateway.get_systemd_unit_path().exists() is answer
    assert config_api.load_config()["gateway"]["service_install_choice"] == (
        "install" if answer else "decline")


@pytest.mark.platforms("linux")
def test_installer_opt_in_installs_without_a_terminal_and_never_starts(supervisor, monkeypatch):
    """``install.sh --install-gateway-service``: ``install --if-missing --start-on-login
    --no-start-now`` with stdin closed enables the login unit, records install, starts nothing.
    A recorded decline still wins over the flag."""
    from argparse import Namespace

    _profile, calls = supervisor
    monkeypatch.setattr(gateway, "prompt_yes_no", lambda *a: pytest.fail("no prompt without a terminal"))
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    args = Namespace(if_missing=True, force=False, system=False, run_as_user=None,
                     start_now=False, start_on_login=True)
    config_api.save_config({"gateway": {"service_install_choice": "decline"}})
    gateway._cmd_install(args)
    assert not gateway.get_systemd_unit_path().exists()
    config_api.save_config({"gateway": {"service_install_choice": None}})
    gateway._cmd_install(args)
    assert gateway.get_systemd_unit_path().exists()
    assert config_api.load_config()["gateway"]["service_install_choice"] == "install"
    assert any("enable" in op for op in _operations(calls))
    assert not any("start" in op or "restart" in op for op in _operations(calls))


@pytest.mark.platforms("linux")
@pytest.mark.parametrize("where", ["container", "managed", "termux", "unsupported"])
def test_installer_opt_in_degrades_to_exit_zero_where_no_service_can_run(supervisor, monkeypatch, capsys, where):
    from argparse import Namespace
    import thor_constants

    _profile, calls = supervisor
    monkeypatch.setattr(thor_constants, "is_container", lambda: where == "container")
    monkeypatch.setattr(config_api, "is_managed", lambda: where == "managed")
    monkeypatch.setattr(gateway, "_service_mgmt_blocked", lambda: where == "termux")
    if where == "unsupported":
        monkeypatch.setattr(gateway, "_service_backend", lambda **kw: None)
    assert setup_service.service_unavailable_reason() == where
    if where != "managed":  # managed: ``gateway install`` itself already prints and returns 0
        gateway._cmd_install(Namespace(if_missing=True, force=False, system=False, run_as_user=None,
                                       start_now=False, start_on_login=True))
        assert f"Gateway service not installed ({where})" in capsys.readouterr().out
    assert not gateway.get_systemd_unit_path().exists()
    assert not any(set(op) & {"enable", "start"} for op in _operations(calls))


@pytest.mark.platforms("linux")
def test_service_status_json_is_one_read_only_line(supervisor, capsys):
    from argparse import Namespace
    from thor_cli.gateway_runtime_cli import cmd_gateway_service_status

    profile, calls = supervisor
    config_api.save_config({"gateway": {"service_install_choice": None}})
    before = (profile / "config.yaml").read_bytes()
    with pytest.raises(SystemExit) as exc:
        cmd_gateway_service_status(Namespace(json=True))
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    assert json.loads(out) == {"available": True, "backend": "systemd", "installed": False,
                               "enabled": False, "choice": None, "managed": False, "reason": None}
    assert (profile / "config.yaml").read_bytes() == before
    assert not any(set(op) & {"enable", "start", "daemon-reload"} for op in _operations(calls))
    assert not gateway.get_systemd_unit_path().exists()


@pytest.mark.platforms("linux")
def test_install_decline_records_choice_and_installs_nothing(supervisor):
    _profile, calls = supervisor
    args = _parse(["gateway", "install", "--decline"], lambda a: pytest.fail("--decline installs nothing"))
    args.func(args)
    assert config_api.load_config()["gateway"]["service_install_choice"] == "decline"
    assert not gateway.get_systemd_unit_path().exists()
    assert _operations(calls) == []


@pytest.mark.platforms("linux")
@pytest.mark.parametrize("decline", [False, True])
def test_uninstall_records_decline_only_when_asked(supervisor, decline):
    from argparse import Namespace

    config_api.save_config({"gateway": {"service_install_choice": "install"}})
    ran = []
    run = setup_service.with_service_choice(ran.append)
    args = Namespace(gateway_command="uninstall", decline=decline)
    run(args)
    assert ran == [args]
    assert config_api.load_config()["gateway"]["service_install_choice"] == ("decline" if decline else "install")


@pytest.mark.parametrize("argv", [["gateway", "install"], ["gateway", "uninstall", "--decline"],
                                  ["gateway", "install", "--start-on-login", "--no-start-now"],
                                  ["gateway", "service-status", "--json"]])
def test_install_uninstall_and_service_status_reach_the_gateway_command(monkeypatch, argv):
    ran = []
    monkeypatch.setattr(setup_service, "record_service_choice", lambda choice: ran.append(choice))
    monkeypatch.setattr(setup_service, "service_enabled", lambda backend, **kw: False)
    if argv[1] == "service-status":
        import thor_cli.gateway_runtime_cli as runtime_cli
        monkeypatch.setattr(runtime_cli, "cmd_gateway_service_status",
                            lambda a: ran.append("service-status"))
        # The parser binds the imported function at build time, so patch before parsing.
        import thor_cli.subcommands.gateway as gateway_parser
        monkeypatch.setattr(gateway_parser, "cmd_gateway_service_status",
                            lambda a: ran.append("service-status"), raising=False)
    args = _parse(argv, lambda a: ran.append(a.gateway_command))
    args.func(args)
    assert ran[0] == argv[1]
    assert ran[1:] == (["decline"] if "--decline" in argv else [])


@pytest.mark.platforms("linux")
def test_service_status_enabled_needs_an_enabled_unit_and_opt_in_reenables_it(supervisor):
    """A unit installed with ``--no-start-on-login`` is installed but not enabled. The installers'
    ``install --if-missing --start-on-login --no-start-now`` then enables it, starting nothing."""
    from argparse import Namespace

    _profile, calls = supervisor
    gateway._cmd_install(Namespace(start_now=False, start_on_login=False))
    status = setup_service.service_status()
    assert (status["installed"], status["enabled"]) == (True, False)
    args = _parse(["gateway", "install", "--if-missing", "--start-on-login", "--no-start-now"],
                  gateway._cmd_install)
    args.func(args)
    status = setup_service.service_status()
    assert (status["installed"], status["enabled"], status["choice"]) == (True, True, "install")
    assert not any("start" in op for op in _operations(calls))


@pytest.mark.platforms("linux")
def test_uninstall_keep_running_turns_off_login_start_and_leaves_the_gateway_running(supervisor):
    from argparse import Namespace

    _profile, calls = supervisor
    gateway._cmd_install(Namespace(start_now=True, start_on_login=True))
    assert setup_service.service_status()["enabled"] is True
    args = _parse(["gateway", "uninstall", "--decline", "--keep-running"],
                  lambda a: pytest.fail("--keep-running never runs the full uninstall"))
    args.func(args)
    status = setup_service.service_status()
    assert (status["enabled"], status["choice"]) == (False, "decline")
    assert gateway._is_service_running()
    operations = _operations(calls)
    assert any("disable" in op for op in operations)
    assert not any(set(op) & {"stop", "kill"} for op in operations)


@pytest.mark.platforms("linux")
def test_installer_if_missing_keeps_a_saved_opt_out_and_explicit_install_overrides_it(supervisor):
    """Startup turned off leaves a disabled unit and a saved decline. The installers'
    ``--if-missing --start-on-login --no-start-now`` keeps it off; a plain
    ``install --start-on-login --no-start-now`` turns it back on. Neither stops the gateway."""
    from argparse import Namespace

    _profile, calls = supervisor
    gateway._cmd_install(Namespace(start_now=True, start_on_login=True))
    off = _parse(["gateway", "uninstall", "--decline", "--keep-running"],
                 lambda a: pytest.fail("--keep-running never runs the full uninstall"))
    off.func(off)
    installer = _parse(["gateway", "install", "--if-missing", "--start-on-login", "--no-start-now"],
                       gateway._cmd_install)
    installer.func(installer)
    status = setup_service.service_status()
    assert (status["installed"], status["enabled"], status["choice"]) == (True, False, "decline")
    settings = _parse(["gateway", "install", "--start-on-login", "--no-start-now"], gateway._cmd_install)
    settings.func(settings)
    status = setup_service.service_status()
    assert (status["installed"], status["enabled"], status["choice"]) == (True, True, "install")
    assert gateway._is_service_running()
    assert not any(set(op) & {"stop", "kill", "restart"} for op in _operations(calls))
