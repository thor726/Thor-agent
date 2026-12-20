"""Startup update offer: Update now / Later / skip this version."""
from types import SimpleNamespace

import pytest

from thor_cli import banner, startup_update_offer
from thor_cli import config as config_mod
from thor_cli import relaunch as relaunch_mod


def _result(**over):
    base = {"updateAvailable": True, "behind": -1, "sourceVersion": "0.25.0",
            "targetSha": "a" * 40}
    base.update(over)
    return base


def _args(**over):
    base = {"query": None, "oneshot_exit": False, "output_format": "text"}
    base.update(over)
    return SimpleNamespace(**base)


@pytest.fixture
def offer_env(monkeypatch):
    """Interactive launch with a finished check and no managed install."""
    state = {"result": _result(), "config": {}, "choice": 1, "suppressed": 0,
             "saved": [], "cleared": 0, "updated": 0, "relaunched": 0,
             "update_ok": True}
    monkeypatch.delenv("THOR_UPDATE_PROMPT_DONE", raising=False)
    monkeypatch.delenv("THOR_NONINTERACTIVE", raising=False)
    monkeypatch.setattr(startup_update_offer, "_is_interactive", lambda args: True)
    monkeypatch.setattr(banner, "get_update_check_result",
                        lambda timeout=0: state["result"])
    monkeypatch.setattr(banner, "suppress_update_notice",
                        lambda: state.__setitem__("suppressed", state["suppressed"] + 1))
    monkeypatch.setattr(config_mod, "load_config", lambda: state["config"])
    monkeypatch.setattr(config_mod, "get_managed_update_command", lambda: None)
    monkeypatch.setattr(config_mod, "set_config_value",
                        lambda k, v: state["saved"].append((k, v)))
    monkeypatch.setattr(startup_update_offer, "_prompt", lambda result: state["choice"])
    monkeypatch.setattr(startup_update_offer, "clear_skipped_version",
                        lambda: state.__setitem__("cleared", state["cleared"] + 1))

    def fake_update():
        state["updated"] += 1
        return state["update_ok"]

    monkeypatch.setattr(startup_update_offer, "_update_now", fake_update)
    monkeypatch.setattr(relaunch_mod, "relaunch",
                        lambda extra: state.__setitem__("relaunched", state["relaunched"] + 1))
    return state


def _offer(**over):
    kw = {"provider_configured": True, "prefetch_enabled": True}
    kw.update(over)
    startup_update_offer.maybe_offer_update(_args(), **kw)


def test_later_stores_nothing_and_offers_again(offer_env):
    _offer()
    _offer()
    assert offer_env["saved"] == []
    assert offer_env["updated"] == 0
    assert offer_env["suppressed"] == 2


def test_skip_stores_this_version_only(offer_env):
    offer_env["choice"] = 2
    _offer()
    assert offer_env["saved"] == [("updates.skipped_version", "0.25.0")]


def test_skipped_version_not_offered_but_next_version_is(offer_env):
    offer_env["config"] = {"updates": {"skipped_version": "0.25.0"}}
    _offer()
    assert offer_env["suppressed"] == 1  # banner stays quiet for the skip
    offer_env["result"] = _result(sourceVersion="0.26.0")
    _offer()
    assert offer_env["suppressed"] == 2  # menu shown for the newer version


def test_main_channel_skip_uses_target_commit(offer_env):
    offer_env["result"] = _result(sourceVersion=None, behind=3)
    offer_env["choice"] = 2
    _offer()
    assert offer_env["saved"] == [("updates.skipped_version", "a" * 40)]


def test_update_now_updates_clears_skip_and_relaunches(offer_env):
    offer_env["choice"] = 0
    _offer()
    assert offer_env["updated"] == 1
    assert offer_env["cleared"] == 1
    assert offer_env["relaunched"] == 1


def test_update_failure_continues_without_relaunch(offer_env, capsys):
    offer_env["choice"] = 0
    offer_env["update_ok"] = False
    _offer()
    assert offer_env["relaunched"] == 0
    assert "Continuing with the current version" in capsys.readouterr().out


@pytest.mark.parametrize("result", [
    None,
    {"updateAvailable": False, "behind": 0},
    _result(error="fetch-failed"),
    _result(rollback=True),
    _result(aheadOfRelease=True),
    _result(sourceVersion=None, targetSha=None),
])
def test_no_offer_when_nothing_new(offer_env, result):
    offer_env["result"] = result
    _offer()
    assert offer_env["saved"] == [] and offer_env["updated"] == 0


def test_no_offer_without_provider_or_prefetch(offer_env):
    _offer(provider_configured=False)
    _offer(prefetch_enabled=False)
    assert offer_env["suppressed"] == 0


def test_no_offer_for_managed_install(offer_env, monkeypatch):
    monkeypatch.setattr(config_mod, "get_managed_update_command", lambda: "nix profile upgrade thor")
    _offer()
    assert offer_env["suppressed"] == 0  # banner keeps naming the real command


def test_interactive_gate(monkeypatch):
    monkeypatch.delenv("THOR_UPDATE_PROMPT_DONE", raising=False)
    monkeypatch.delenv("THOR_NONINTERACTIVE", raising=False)
    monkeypatch.setattr(startup_update_offer.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(startup_update_offer.sys.stdout, "isatty", lambda: True)
    assert startup_update_offer._is_interactive(_args())
    assert not startup_update_offer._is_interactive(_args(query="hi"))
    assert not startup_update_offer._is_interactive(_args(oneshot_exit=True))
    assert not startup_update_offer._is_interactive(_args(output_format="json"))
    monkeypatch.setenv("THOR_NONINTERACTIVE", "1")
    assert not startup_update_offer._is_interactive(_args())


def test_prompt_escape_and_ctrl_c_mean_later(monkeypatch):
    from thor_cli import curses_ui

    seen = {}

    def fake_menu(title, choices, selected=0, cancel_returns=None):
        seen.update(title=title, choices=choices, selected=selected,
                    cancel_returns=cancel_returns)
        return cancel_returns

    monkeypatch.setattr(curses_ui, "curses_radiolist", fake_menu)
    assert startup_update_offer._prompt(_result()) == 1
    assert seen["choices"] == ["Update now", "Later",
                                "Don't show again until the next version"]
    assert seen["selected"] == 1 and seen["cancel_returns"] == 1

    def boom(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(curses_ui, "curses_radiolist", boom)
    assert startup_update_offer._prompt(_result()) == 1


def test_title_names_version_and_behind_count():
    assert "v0.25.0" in startup_update_offer._title(_result())
    assert "3 commits behind" in startup_update_offer._title(
        _result(sourceVersion=None, behind=3))


def test_clear_skipped_version_only_when_set(monkeypatch):
    unset = []
    monkeypatch.setattr(config_mod, "unset_config_value", unset.append)
    monkeypatch.setattr(config_mod, "load_config",
                        lambda: {"updates": {"skipped_version": "0.25.0"}})
    startup_update_offer.clear_skipped_version()
    assert unset == ["updates.skipped_version"]
    monkeypatch.setattr(config_mod, "load_config", dict)
    startup_update_offer.clear_skipped_version()
    assert unset == ["updates.skipped_version"]
