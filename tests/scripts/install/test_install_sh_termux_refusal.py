"""install.sh gives Termux the same one command as a PC.

The signed APT package is the only supported shape on a phone, so the
Termux branch does the key/source steps itself: download key.asc, verify
the fingerprint, write the signed-by source, pkg update, pkg install.
Setup stays a separate step after install. --stage stays refused.
"""
import os
from pathlib import Path
import subprocess

import pytest

INSTALL_SH = Path(__file__).resolve().parent.parent.parent.parent / "scripts" / "install.sh"
FINGERPRINT = "44969DB159D830565B70A3131C5E92BA0B3E5A40"


def _fake_tools(tmp_path, fingerprint=FINGERPRINT, version="0.24.0-1", installed=None):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    state = tmp_path / "installed-version"
    state.write_text(installed if installed is not None else version)
    (bin_dir / "pkg").write_text(f'#!/bin/sh\necho "pkg $*" >> {log}\n')
    (bin_dir / "apt-get").write_text(
        f'#!/bin/sh\necho "apt-get $*" >> {log}\n'
        f'for arg in "$@"; do case "$arg" in thor-agent=*) echo "${{arg#thor-agent=}}" > {state};; esac; done\n'
    )
    (bin_dir / "dpkg-query").write_text(
        f'#!/bin/sh\necho "dpkg-query $*" >> {log}\ncat {state}\n'
    )
    (bin_dir / "curl").write_text(
        f'#!/bin/sh\necho "curl $*" >> {log}\n'
        'for arg in "$@"; do case "$arg" in */Packages) '
        f'printf "Package: thor-agent\\nVersion: {version}\\n"; exit 0;; esac; done\n'
        'while [ $# -gt 0 ]; do [ "$1" = -o ] && { echo fake-key > "$2"; }; shift; done\n'
    )
    (bin_dir / "gpg").write_text(
        f'#!/bin/sh\necho "gpg $*" >> {log}\necho "fpr:::::::::{fingerprint}:"\n'
    )
    for tool in ("pkg", "apt-get", "dpkg-query", "curl", "gpg"):
        (bin_dir / tool).chmod(0o755)
    return bin_dir, log


def _termux_env(tmp_path, bin_dir):
    prefix = tmp_path / "data/data/com.termux/files/usr"
    prefix.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if k not in ("TERMUX_VERSION", "PREFIX")}
    env.update(
        PATH=f"{bin_dir}:{env['PATH']}",
        PREFIX=prefix.as_posix(),
        HOME=tmp_path.as_posix(),
        THOR_HOME=(tmp_path / "home").as_posix(),
        THOR_INSTALL_DIR=(tmp_path / "install").as_posix(),
    )
    return env, prefix


def _run(env, *args):
    return subprocess.run(["bash", INSTALL_SH.as_posix(), *args],
                          env=env, capture_output=True, text=True, timeout=30, check=False)


def test_termux_one_command_installs_from_signed_apt(tmp_path):
    bin_dir, log = _fake_tools(tmp_path)
    env, prefix = _termux_env(tmp_path, bin_dir)
    result = _run(env)
    assert result.returncode == 0, result.stderr
    calls = log.read_text()
    assert "curl -fsSL https://github.com/thor726/Thor-agent/releases/download/apt-stable/key.asc" in calls
    assert "pkg update -y" in calls
    assert "apt-get install -y --allow-downgrades thor-agent=0.24.0-1" in calls
    key = prefix / "etc/apt/keyrings/thor-agent.asc"
    source = prefix / "etc/apt/sources.list.d/thor-agent.list"
    assert key.read_text() == "fake-key\n"
    assert source.read_text() == (
        f"deb [signed-by={key}] "
        "https://github.com/thor726/Thor-agent/releases/download/apt-stable/ ./\n"
    )
    assert "thor setup" in result.stdout
    assert not (tmp_path / "install").exists()


def test_termux_channel_main_uses_canary(tmp_path):
    bin_dir, log = _fake_tools(tmp_path)
    env, prefix = _termux_env(tmp_path, bin_dir)
    result = _run(env, "--channel", "main")
    assert result.returncode == 0, result.stderr
    assert "apt-canary/key.asc" in log.read_text()
    assert "apt-canary/ ./" in (prefix / "etc/apt/sources.list.d/thor-agent.list").read_text()


def test_termux_rerun_repairs_source_without_key(tmp_path):
    # The NO_PUBKEY state: source file exists, its key was never installed.
    bin_dir, _log = _fake_tools(tmp_path)
    env, prefix = _termux_env(tmp_path, bin_dir)
    sources = prefix / "etc/apt/sources.list.d"
    sources.mkdir(parents=True)
    (sources / "thor-agent.list").write_text("deb [signed-by=/gone/thor-agent.asc] https://example.invalid/ ./\n")
    result = _run(env)
    assert result.returncode == 0, result.stderr
    assert (prefix / "etc/apt/keyrings/thor-agent.asc").exists()
    assert "/gone/" not in (sources / "thor-agent.list").read_text()


def test_termux_fingerprint_mismatch_refuses(tmp_path):
    bin_dir, log = _fake_tools(tmp_path, fingerprint="0" * 40)
    env, prefix = _termux_env(tmp_path, bin_dir)
    result = _run(env)
    assert result.returncode != 0
    assert "fingerprint mismatch" in result.stderr
    assert "apt-get install" not in log.read_text()
    assert not (prefix / "etc/apt/sources.list.d/thor-agent.list").exists()


@pytest.mark.parametrize("marker", [{"TERMUX_VERSION": "0.118.0"}, {"PREFIX": "/data/data/com.termux/files/usr"}])
def test_termux_stage_is_refused_with_one_command_hint(tmp_path, marker):
    env = {k: v for k, v in os.environ.items() if k not in ("TERMUX_VERSION", "PREFIX")}
    env.update(marker, HOME=tmp_path.as_posix(), THOR_HOME=(tmp_path / "home").as_posix(),
               THOR_INSTALL_DIR=(tmp_path / "install").as_posix())
    result = subprocess.run(["bash", INSTALL_SH.as_posix(), "--stage", "prerequisites"],
                            env=env, capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode != 0
    assert "scripts/install.sh | bash" in result.stderr
    assert not (tmp_path / "install").exists()


def test_plain_linux_host_passes_platform_check(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in ("TERMUX_VERSION", "PREFIX")}
    env.update(HOME=tmp_path.as_posix(), THOR_HOME=(tmp_path / "home").as_posix(),
               THOR_INSTALL_DIR=(tmp_path / "install").as_posix())
    result = subprocess.run(["bash", INSTALL_SH.as_posix(), "--stage", "prerequisites"],
                            env=env, capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr


def test_termux_channel_switch_pins_exact_version_with_allow_downgrades(tmp_path):
    # A canary sorts older than stable to apt, so switching channels must pin
    # the exact target version and allow the downgrade, or the old package
    # silently stays while the script claims success.
    canary = "0.24.0~canary.20261224T142021Z-1"
    bin_dir, log = _fake_tools(tmp_path, version=canary, installed="0.24.0-1")
    env, _prefix = _termux_env(tmp_path, bin_dir)
    result = _run(env, "--channel", "main")
    assert result.returncode == 0, result.stderr
    calls = log.read_text()
    assert f"apt-get install -y --allow-downgrades thor-agent={canary}" in calls
    assert canary in result.stdout


def test_termux_install_fails_when_version_does_not_change(tmp_path):
    # apt reporting success without landing the target version is a failure,
    # never a claimed success.
    bin_dir, _log = _fake_tools(tmp_path, version="0.25.0-1", installed="0.24.0-1")
    # apt-get that does nothing: the installed version stays behind.
    (bin_dir / "apt-get").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "apt-get").chmod(0o755)
    env, _prefix = _termux_env(tmp_path, bin_dir)
    result = _run(env)
    assert result.returncode != 0
    assert "was not installed" in result.stderr
    assert "Thor installed" not in result.stdout
