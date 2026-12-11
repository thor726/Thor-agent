"""ByteRover and RetainDB left core for the Hermes Labs repo: a home still configured for one gets
its catalog plugin installed automatically, and the line that says so also says, once, that nobody
supports it any more. A maintained provider's install line carries no such notice."""
from pathlib import Path

import pytest

from thor_cli import memory_provider_migration as mig


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("THOR_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text("memory:\n  provider: honcho\n  honcho:\n    workspace: keep-me\n")
    monkeypatch.setattr(mig, "provider_present", lambda name, home: (home / "plugins" / name).is_dir())
    return tmp_path


@pytest.mark.parametrize(("name", "label"), [("byterover", "ByteRover"), ("retaindb", "RetainDB")])
def test_labs_provider_is_installed_once_with_the_unsupported_notice(tmp_path, monkeypatch, name, label):
    """A home still configured for a Labs provider gets its catalog plugin at agent start with the
    consent the built-in carried, the install line says once that it is no longer supported, the
    next start installs nothing, and memory.provider is untouched. Real provider lookup: nothing
    in core answers for these names any more."""
    from pm import install as pm_install

    config = f"memory:\n  provider: {name}\n"
    (tmp_path / "config.yaml").write_text(config, encoding="utf-8")
    monkeypatch.setenv("THOR_HOME", str(tmp_path))
    monkeypatch.setattr(mig, "_attempted", set())
    monkeypatch.setattr(mig, "catalog_source", lambda n: n)
    monkeypatch.setattr(pm_install, "lazy_installs_allowed", lambda: True)
    installs: list[tuple[str, bool]] = []

    def installer(home, *, consent=None):
        def install(plugin):
            plugin_dir = home / "plugins" / plugin
            plugin_dir.mkdir(parents=True)
            (plugin_dir / "__init__.py").write_text("class P(MemoryProvider): ...\n", encoding="utf-8")
            installs.append((plugin, consent))
            return {"ok": True}
        return install

    monkeypatch.setattr(mig, "_install_into", installer)
    said: list[str] = []
    assert mig.recover_at_startup(name, say=said.append) is True
    monkeypatch.setattr(mig, "_attempted", set())  # the next process start
    assert mig.recover_at_startup(name, say=said.append) is False
    assert installs == [(name, True)]
    assert len(said) == 1 and f"{label} is now a Hermes Labs plugin: built by Nous Research, not supported" in said[0]
    assert (tmp_path / "config.yaml").read_text(encoding="utf-8") == config


def test_maintained_provider_install_line_carries_no_labs_notice(home, monkeypatch):
    monkeypatch.setattr(mig, "catalog_source", lambda name: name)
    said: list[str] = []
    mig.migrate_home(home, install=lambda n: (home / "plugins" / n).mkdir(parents=True) or {"ok": True}, say=said.append)
    assert len(said) == 1 and "Hermes Labs" not in said[0]


def _labs_profile(tmp_path, monkeypatch, name="byterover"):
    """A named profile configured for a Labs provider, seen from a process launched on another home."""
    launch = tmp_path / "launch"
    work = launch / "profiles" / "work"
    work.mkdir(parents=True)
    (work / "config.yaml").write_text(f"memory:\n  provider: {name}\n", encoding="utf-8")
    monkeypatch.setenv("THOR_HOME", str(launch))
    monkeypatch.setattr(mig, "catalog_source", lambda n: n)
    return work


def test_labs_provider_messages_aim_every_command_at_the_affected_profile(tmp_path, monkeypatch):
    """A line printed by the `work` profile's gateway or Desktop is pasted into a shell whose default
    profile is another one: every command it names must carry `-p work`, on success and on failure."""
    work = _labs_profile(tmp_path, monkeypatch)
    said: list[str] = []
    assert mig.migrate_home(work, install=lambda n: {"ok": False, "error": "offline"}, say=said.append) is None
    assert mig.migrate_home(work, install=lambda n: (work / "plugins" / n).mkdir(parents=True) or {"ok": True},
                            say=said.append) == "byterover"
    failed, installed = said
    assert "`thor -p work plugins install byterover`" in failed and "not supported" in failed
    assert "`thor memory status`" in installed and "not supported" in installed


def test_labs_notice_reaches_startup_when_lazy_installs_are_off(tmp_path, monkeypatch):
    """With lazy installs off Thor fetches nothing, but the line telling the user to install the
    Labs provider themselves must still say it is unsupported, and aim at the profile that printed it."""
    from pm import install as pm_install
    from thor_constants import reset_thor_home_override, set_thor_home_override

    work = _labs_profile(tmp_path, monkeypatch)
    monkeypatch.setattr(mig, "_attempted", set())
    monkeypatch.setattr(pm_install, "lazy_installs_allowed", lambda: False)
    said: list[str] = []
    token = set_thor_home_override(str(work))
    try:
        assert mig.recover_at_startup("byterover", say=said.append) is False
    finally:
        reset_thor_home_override(token)
    assert len(said) == 1
    assert "ByteRover is now a Hermes Labs plugin: built by Nous Research, not supported" in said[0]
    assert "`thor -p work plugins install byterover`" in said[0]
