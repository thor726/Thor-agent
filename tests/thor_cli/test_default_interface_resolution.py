"""Thor has one terminal interface.

The Thor Agent banner with the hammer is the only terminal surface, on every
platform. Legacy ``--tui``/``--native`` flags, ``THOR_TUI=1`` and
``display.interface: tui`` are accepted so old commands and configs keep
working, but they open the same terminal as a bare ``thor``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from thor_cli import main as m


@pytest.fixture(autouse=True)
def _reset_early_cache(monkeypatch):
    monkeypatch.setattr(m, "_EARLY_INTERFACE_CACHE", None)
    monkeypatch.delenv("THOR_TUI", raising=False)
    yield
    monkeypatch.setattr(m, "_EARLY_INTERFACE_CACHE", None)


def _args(**kw):
    kw.setdefault("cli", False)
    kw.setdefault("tui", False)
    kw.setdefault("tui_native", False)
    return SimpleNamespace(**kw)


class TestSingleTerminal:
    @pytest.mark.parametrize("kw", [{}, {"cli": True}, {"tui": True}, {"tui_native": True}])
    def test_every_flag_resolves_to_the_one_terminal(self, kw):
        assert m._resolve_use_tui(_args(**kw)) is False

    def test_env_and_config_do_not_open_a_second_terminal(self, monkeypatch, tmp_path):
        monkeypatch.setenv("THOR_TUI", "1")
        (tmp_path / "config.yaml").write_text("display:\n  interface: tui\n")
        monkeypatch.setenv("THOR_HOME", str(tmp_path))
        assert m._resolve_use_tui(_args()) is False
        assert m._wants_tui_early(["--tui"]) is False
        assert m._wants_tui_early([]) is False
        assert m._is_tui_chat_launch(_args(command="chat", tui=True)) is False

    def test_compact_banner_names_thor_agent_with_the_bolt(self):
        from thor_cli.cli_render import _build_compact_banner

        banner = _build_compact_banner()
        assert "⚡" in banner and "Thor Agent" in banner
        assert "NOUS" not in banner and "☤" not in banner


class TestParserFlags:
    def _parser(self):
        from thor_cli._parser import build_top_level_parser

        parser, _subparsers, _chat = build_top_level_parser()
        return parser

    def test_legacy_flags_still_parse_at_both_levels(self):
        parser = self._parser()
        assert parser.parse_args(["--cli"]).cli is True
        assert parser.parse_args(["chat", "--tui"]).tui is True
        assert parser.parse_args(["--native"]).tui_native is True
        assert parser.parse_args(["chat", "--tui-native"]).tui_native is True

    def test_help_offers_one_terminal_only(self):
        help_text = self._parser().format_help()
        assert "--tui" not in help_text
        assert "modern TUI" not in help_text
        assert "display.interface" not in help_text

    def test_legacy_flags_are_relaunch_inherited(self):
        from thor_cli.relaunch import _INHERITED_FLAGS_TABLE

        inherited = {flag for flag, _takes_value in _INHERITED_FLAGS_TABLE}
        assert {"--cli", "--tui", "--native", "--tui-native"} <= inherited
