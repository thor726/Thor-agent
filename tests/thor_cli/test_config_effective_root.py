"""Item 7 (Fase 1 sync): ``thor_cli.config_effective.load_root_config``.

Ported from upstream v1.0.0 ``hermes_cli/config_effective.py``: the root home's merged config,
never the context-local profile override; a managed worker serving a named profile raises
``RootConfigUnavailable`` instead of handing back the profile's snapshot as the root's.
Dependencies are monkeypatched: these tests pin the branching, not the real config cache.
"""

from pathlib import Path

import pytest

import thor_cli.config_effective as config_effective_mod
from thor_cli.config_effective import RootConfigUnavailable, load_root_config


def test_worker_snapshot_in_root_home_returns_the_snapshot_read(monkeypatch):
    monkeypatch.setattr(config_effective_mod, "worker_config_snapshot", lambda: {"model": {"default": "m"}})
    monkeypatch.setattr(config_effective_mod, "get_thor_home", lambda: Path("/home/root"))
    monkeypatch.setattr(config_effective_mod, "get_default_thor_root", lambda: Path("/home/root"))
    monkeypatch.setattr(config_effective_mod._config, "load_config", lambda: {"model": {"default": "m"}})
    assert load_root_config() == {"model": {"default": "m"}}


def test_worker_snapshot_in_named_profile_raises(monkeypatch):
    monkeypatch.setattr(config_effective_mod, "worker_config_snapshot", lambda: {"model": {"default": "m"}})
    monkeypatch.setattr(config_effective_mod, "get_thor_home", lambda: Path("/home/root/profiles/work"))
    monkeypatch.setattr(config_effective_mod, "get_default_thor_root", lambda: Path("/home/root"))
    with pytest.raises(RootConfigUnavailable):
        load_root_config()


def test_no_snapshot_binds_the_root_scope_without_secrets(monkeypatch):
    bound = {}

    class _Scope:
        def __enter__(self):
            return None

        def __exit__(self, *exc):
            return False

    def _bind(home, *, hydrate_secrets=True):
        bound["home"] = home
        bound["hydrate_secrets"] = hydrate_secrets
        return _Scope()

    monkeypatch.setattr(config_effective_mod, "worker_config_snapshot", lambda: None)
    monkeypatch.setattr(config_effective_mod, "get_default_thor_root", lambda: Path("/home/root"))
    monkeypatch.setattr(config_effective_mod, "bind_profile_scope", _bind)
    monkeypatch.setattr(config_effective_mod._config, "load_config", lambda: {"model": {"default": "m"}})
    assert load_root_config() == {"model": {"default": "m"}}
    assert bound["home"] == Path("/home/root")
    assert bound["hydrate_secrets"] is False
