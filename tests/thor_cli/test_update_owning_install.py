"""``thor update`` from a PM environment's workspace goes to the checkout that owns it (#122627)."""
import json
import sys
from types import SimpleNamespace

import pytest

from thor_cli import update_owning_install
from thor_cli.update_owning_install import owning_install_root, retarget_to_owning_install
from pm.environments import install_key


def test_pm_generation_venv_is_owned_by_the_checkout_its_install_key_names(tmp_path, monkeypatch):
    checkout = tmp_path / "thor-agent"
    (checkout / "thor_cli").mkdir(parents=True)
    (checkout / "thor_cli" / "main.py").write_text("", encoding="utf-8")
    state = tmp_path / "installs" / install_key(checkout)
    generation = state / "environments" / "0123abcd"
    (generation / "venv").mkdir(parents=True)
    workspace = generation / "workspace"
    (workspace / "thor_cli").mkdir(parents=True)
    (workspace / "thor_cli" / "main.py").write_text("", encoding="utf-8")
    (state / "inputs").mkdir()
    record = state / "inputs" / ".project-root"
    record.write_text(str(checkout), encoding="utf-8")
    monkeypatch.setattr(sys, "prefix", str(generation / "venv"))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "python"))
    monkeypatch.delenv("PYTHONPATH", raising=False)

    assert owning_install_root(workspace) == checkout.resolve()

    record.write_text(str(tmp_path / "elsewhere"), encoding="utf-8")  # not the path the key hashes
    assert owning_install_root(workspace) is None


def _owned_workspace(tmp_path, monkeypatch, mechanism):
    """A workspace whose in-tree venv is owned by another checkout, stamped ``mechanism``."""
    checkout = tmp_path / "thor-agent"
    (checkout / "thor_cli").mkdir(parents=True)
    (checkout / "thor_cli" / "main.py").write_text("", encoding="utf-8")
    state = tmp_path / "installs" / install_key(checkout)
    generation = state / "environments" / "0123abcd"
    (generation / "venv").mkdir(parents=True)
    workspace = generation / "workspace"
    (workspace / "thor_cli").mkdir(parents=True)
    (workspace / "thor_cli" / "main.py").write_text("", encoding="utf-8")
    (state / "inputs").mkdir()
    (state / "inputs" / ".project-root").write_text(str(checkout), encoding="utf-8")
    if mechanism is not None:
        (workspace / "install-stamp.json").write_text(
            json.dumps({"updateMechanism": mechanism}), encoding="utf-8")
    monkeypatch.setattr(sys, "prefix", str(generation / "venv"))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "python"))
    monkeypatch.delenv("PYTHONPATH", raising=False)
    assert owning_install_root(workspace) == checkout.resolve()
    return workspace


def _record_spawns(monkeypatch):
    calls = []
    monkeypatch.setattr(update_owning_install, "subprocess",
                        SimpleNamespace(call=lambda *args, **kwargs: calls.append(args) or 0))
    return calls


@pytest.mark.parametrize("mechanism", ["external", "microsoft-store", "app-installer", "electron-updater"])
def test_retarget_never_spawns_for_a_tree_whose_stamp_names_another_updater(
        tmp_path, monkeypatch, mechanism):
    """A sealed tree's stamp says someone else owns updates: no child is spawned.

    The retarget must return so ``cmd_update`` reaches the admission gate, which
    refuses with exit 2 — instead of re-execing pytest's argv in the owning
    checkout before the gate ever runs.
    """
    workspace = _owned_workspace(tmp_path, monkeypatch, mechanism)
    calls = _record_spawns(monkeypatch)

    assert retarget_to_owning_install(workspace) is None
    assert calls == []


@pytest.mark.parametrize("mechanism", ["self", None])
def test_retarget_still_spawns_for_a_self_updating_tree(tmp_path, monkeypatch, mechanism):
    workspace = _owned_workspace(tmp_path, monkeypatch, mechanism)
    calls = _record_spawns(monkeypatch)

    with pytest.raises(SystemExit) as error:
        retarget_to_owning_install(workspace)
    assert error.value.code == 0
    assert len(calls) == 1
