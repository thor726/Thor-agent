"""Thor-adapted port of the upstream MCP picker journey (Phase 1 item 4).

Covers the picker helpers ported from the upstream mcp_picker module: display
sanitising, server actions, live status derivation, tool loading with the
include/exclude overlay, checklist persistence, and per-row actions. Live
server interaction is mocked; no real MCP server is spawned.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from thor_cli.mcp_picker import (
    PickerServer,
    PickerTool,
    build_server_radio_rows,
    execute_server_action,
    format_padded_column,
    load_picker_servers,
    load_server_tools,
    persist_tool_selection,
    run_mcp_picker,
    sanitize_display_text,
    server_actions,
)


@pytest.fixture(autouse=True)
def _isolate_config(tmp_path, monkeypatch):
    """Redirect all config I/O to a temp directory (mirrors test_mcp_config.py)."""
    monkeypatch.setenv("THOR_HOME", str(tmp_path))
    monkeypatch.setattr("thor_cli.config.get_thor_home", lambda: tmp_path)
    monkeypatch.setattr("thor_cli.config.get_config_path", lambda: tmp_path / "config.yaml")
    monkeypatch.setattr("thor_cli.config.get_env_path", lambda: tmp_path / ".env")
    return tmp_path


def _seed_config(tmp_path: Path, mcp_servers: dict) -> None:
    import thor_yaml as yaml

    with open(tmp_path / "config.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump({"mcp_servers": mcp_servers, "_config_version": 9}, f)


def _read_servers(tmp_path: Path) -> dict:
    from thor_cli.config import load_config

    return load_config().get("mcp_servers") or {}


def _servers_cfg():
    return {
        "pick": {"url": "https://mcp.example.test/mcp", "trust": "full",
                 "tools": {"include": ["read_item", "write_item"]}},
        "cli": {"command": "srv-bin", "args": ["--x"]},
    }


def _mock_runtime(monkeypatch, rows):
    monkeypatch.setattr(
        "thor_cli.mcp_config.server_configs_with_sources",
        lambda cfg: (dict(cfg), {name: None for name in cfg}),
    )
    monkeypatch.setattr("tools.mcp_tool_discovery.get_mcp_status", lambda cfg, **kw: rows)
    monkeypatch.setattr("thor_cli.mcp_config._oauth_tokens_present", lambda name: False)


class TestSanitizeAndFormat:
    def test_strips_ansi_and_bidi_and_keeps_first_line(self):
        assert "\x1b" not in sanitize_display_text("\x1b[31mred\x1b[0m\u202ebidi")
        assert sanitize_display_text("first\nsecond") == "first"
        assert sanitize_display_text("a\tb") == "ab"  # tab is a Cc control char: stripped, not spaced

    def test_max_chars_truncates_with_ellipsis(self):
        assert sanitize_display_text("abcdefghij", max_chars=5) == "abcd…"

    def test_format_padded_column_exact_width(self):
        assert len(format_padded_column("demo", 10)) == 10
        assert format_padded_column("demo", 10) == "demo      "
        assert len(format_padded_column("averylongname", 10)) == 10


class TestServerActions:
    def test_disabled_server_only_enables(self):
        srv = PickerServer(name="x", transport="stdio", target="srv-bin",
                           status="disabled", enabled=False)
        assert server_actions(srv) == [("enable", "Enable"), ("back", "Back")]

    def test_auth_required_server_offers_authenticate(self):
        srv = PickerServer(name="x", transport="http", target="https://x/mcp",
                           status="auth_required", auth_mode="oauth")
        assert [a[0] for a in server_actions(srv)] == ["authenticate", "disable", "back"]

    def test_parked_oauth_server_offers_reconnect_and_authenticate(self):
        srv = PickerServer(name="x", transport="http", target="https://x/mcp",
                           status="parked", auth_mode="oauth")
        assert [a[0] for a in server_actions(srv)] == [
            "reconnect", "authenticate", "disable", "back"]

    def test_connected_oauth_server_with_tokens_offers_deauthenticate(self):
        srv = PickerServer(name="x", transport="http", target="https://x/mcp",
                           status="connected", auth_mode="oauth", tool_count=3,
                           has_tokens=True)
        assert [a[0] for a in server_actions(srv)] == [
            "tools", "reconnect", "disable", "deauthenticate", "back"]

    def test_connected_plain_server_has_no_auth_action(self):
        srv = PickerServer(name="x", transport="stdio", target="srv-bin",
                           status="connected", tool_count=2)
        assert [a[0] for a in server_actions(srv)] == ["tools", "reconnect", "disable", "back"]


class TestLoadPickerServers:
    def test_snapshot_merges_config_and_runtime(self, tmp_path, monkeypatch):
        _seed_config(tmp_path, _servers_cfg())
        _mock_runtime(monkeypatch, [
            {"name": "pick", "connected": True, "status": "connected", "tools": 2,
             "needs_auth": False, "disabled": False},
            {"name": "cli", "connected": False, "status": "configured", "tools": 0,
             "needs_auth": False, "disabled": False},
        ])
        servers = load_picker_servers()
        assert [s.name for s in servers] == ["cli", "pick"]
        pick = next(s for s in servers if s.name == "pick")
        assert pick.status == "connected" and pick.tool_count == 2
        assert pick.transport == "http" and pick.auth_mode == "oauth"
        cli = next(s for s in servers if s.name == "cli")
        assert cli.status == "configured" and cli.transport == "stdio"
        assert cli.auth_mode == "none"

    def test_auth_required_from_runtime_row(self, tmp_path, monkeypatch):
        _seed_config(tmp_path, _servers_cfg())
        _mock_runtime(monkeypatch, [
            {"name": "pick", "connected": False, "status": "configured", "tools": 0,
             "needs_auth": True, "disabled": False},
        ])
        servers = load_picker_servers()
        pick = next(s for s in servers if s.name == "pick")
        assert pick.status == "auth_required"

    def test_build_server_radio_rows(self, tmp_path, monkeypatch):
        _seed_config(tmp_path, _servers_cfg())
        _mock_runtime(monkeypatch, [
            {"name": "pick", "connected": True, "status": "connected", "tools": 2,
             "needs_auth": False, "disabled": False},
        ])
        servers = load_picker_servers()
        rows, labels = build_server_radio_rows(servers)
        assert len(rows) == 2 and len(labels) == 2
        pick_row = next(r for r, s in zip(rows, servers) if s.name == "pick")
        assert "connected" in pick_row[1][0]
        assert build_server_radio_rows(()) == ([], [])


class TestLoadServerTools:
    def _mock_probe(self, monkeypatch, result):
        monkeypatch.setattr(
            "thor_cli.mcp_config.server_configs_with_sources",
            lambda cfg: (dict(cfg), {name: None for name in cfg}),
        )
        monkeypatch.setattr(
            "thor_cli.mcp_config.probe_or_live_mcp_server",
            lambda name, cfg, refresh=False: result,
        )

    def test_live_tools_overlaid_with_include_filter(self, tmp_path, monkeypatch):
        _seed_config(tmp_path, _servers_cfg())
        self._mock_probe(monkeypatch, {"ok": True, "tools": [
            {"name": "read_item", "description": "read",
             "annotations": {"destructiveHint": False}},
            {"name": "write_item", "description": "write",
             "annotations": {"destructiveHint": True}},
            {"name": "other", "description": "other"},
        ]})
        tools, err = load_server_tools("pick")
        assert err is None
        by_name = {t.name: t for t in tools}
        assert by_name["read_item"].enabled is True
        assert by_name["write_item"].enabled is True
        assert by_name["write_item"].destructive is True
        assert by_name["other"].enabled is False

    def test_probe_error_is_reported(self, tmp_path, monkeypatch):
        _seed_config(tmp_path, _servers_cfg())
        self._mock_probe(monkeypatch, {"ok": False, "error": "boom"})
        tools, err = load_server_tools("pick")
        assert tools == () and err == "boom"

    def test_unknown_server(self, tmp_path, monkeypatch):
        _seed_config(tmp_path, _servers_cfg())
        self._mock_probe(monkeypatch, {"ok": True, "tools": []})
        tools, err = load_server_tools("missing")
        assert tools == () and "missing" in (err or "")


class TestPersistToolSelection:
    def test_persist_narrows_include_filter(self, tmp_path, monkeypatch):
        _seed_config(tmp_path, _servers_cfg())
        tools = [
            PickerTool(name="read_item", display_name="read_item", description="read"),
            PickerTool(name="write_item", display_name="write_item", description="write"),
        ]
        msg = persist_tool_selection("pick", tools, {0})
        assert "1/2" in msg
        assert _read_servers(tmp_path)["pick"]["tools"]["include"] == ["read_item"]

    def test_persist_all_enabled_clears_filter(self, tmp_path, monkeypatch):
        _seed_config(tmp_path, _servers_cfg())
        tools = [
            PickerTool(name="read_item", display_name="read_item", description="read"),
            PickerTool(name="write_item", display_name="write_item", description="write"),
        ]
        persist_tool_selection("pick", tools, {0, 1})
        assert "tools" not in _read_servers(tmp_path)["pick"]

    def test_persist_unknown_server_raises(self, tmp_path, monkeypatch):
        _seed_config(tmp_path, _servers_cfg())
        with pytest.raises(KeyError):
            persist_tool_selection("missing", [], set())


class TestExecuteServerAction:
    def test_enable_disable_roundtrip(self, tmp_path, monkeypatch):
        _seed_config(tmp_path, {"pick": {"url": "https://mcp.example.test/mcp"}})
        execute_server_action("pick", "disable")
        assert _read_servers(tmp_path)["pick"]["enabled"] is False
        execute_server_action("pick", "enable")
        assert _read_servers(tmp_path)["pick"].get("enabled", True) is not False

    def test_reconnect_calls_on_reload(self, tmp_path, monkeypatch):
        _seed_config(tmp_path, {"pick": {"url": "https://mcp.example.test/mcp"}})
        reloaded: list[str] = []
        msg = execute_server_action("pick", "reconnect", on_reload=lambda: reloaded.append("x"))
        assert reloaded == ["x"]
        assert "Reconnected" in msg

    def test_deauthenticate_clears_tokens(self, tmp_path, monkeypatch):
        _seed_config(tmp_path, {"pick": {"url": "https://mcp.example.test/mcp"}})
        removed: list[str] = []
        fake_manager = type("M", (), {"remove": lambda self, name: removed.append(name)})()
        monkeypatch.setattr(
            "tools.mcp_oauth_manager.get_manager", lambda: fake_manager)
        msg = execute_server_action("pick", "deauthenticate")
        assert removed == ["pick"]
        assert "Cleared" in msg

    def test_unknown_action_raises(self):
        with pytest.raises(ValueError):
            execute_server_action("pick", "explode")


class TestRunPickerNonTty:
    def test_non_tty_degrades_to_list(self, monkeypatch):
        called: list[object] = []
        monkeypatch.setattr("thor_cli.mcp_config.cmd_mcp_list", lambda args: called.append(args))
        assert run_mcp_picker() == 0
        assert called == [None]


class TestMcpCommandDef:
    def test_mcp_command_registered(self):
        from thor_cli.commands import COMMAND_REGISTRY, resolve_command

        assert any(c.name == "mcp" for c in COMMAND_REGISTRY)
        assert resolve_command("mcp").name == "mcp"
