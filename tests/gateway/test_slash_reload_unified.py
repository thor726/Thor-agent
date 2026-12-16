"""Unified ``/reload`` (Fase 1 item 1): ``/reload mcp|skills`` dispatches to the
old handlers, a bare or unknown subcommand answers usage, and the retired
spellings answer a rename notice instead of running anything."""

from unittest.mock import AsyncMock, patch

import pytest

from tests.gateway.test_unknown_command import _make_event, _make_runner


def _runner_with_mcp_confirm_off():
    runner = _make_runner()
    runner._read_user_config = lambda: {"approvals": {"mcp_reload_confirm": False}}
    runner._execute_mcp_reload = AsyncMock(return_value="MCP reloaded")
    return runner


@pytest.mark.asyncio
async def test_reload_mcp_dispatches_to_mcp_reload():
    runner = _runner_with_mcp_confirm_off()
    result = await runner._handle_reload_command(_make_event("/reload mcp"))
    assert result == "MCP reloaded"
    runner._execute_mcp_reload.assert_awaited_once()


@pytest.mark.asyncio
async def test_reload_skills_dispatches_to_skills_reload():
    runner = _make_runner()
    with patch(
        "agent.skill_commands.reload_skills",
        return_value={"added": [], "removed": [], "total": 3},
    ):
        result = await runner._handle_reload_command(_make_event("/reload skills"))
    assert "3" in result


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["/reload", "/reload foo"])
async def test_reload_bare_or_unknown_answers_usage(text):
    runner = _make_runner()
    result = await runner._handle_reload_command(_make_event(text))
    assert "/reload mcp" in result and "/reload skills" in result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "typed, new", [("/reload-mcp", "/reload mcp"), ("/reload-skills", "/reload skills")]
)
async def test_retired_reload_spelling_answers_rename_not_run(typed, new):
    runner = _runner_with_mcp_confirm_off()
    runner._run_agent = AsyncMock(side_effect=AssertionError("retired command reached the agent"))
    with patch(
        "agent.skill_commands.reload_skills",
        side_effect=AssertionError("retired command ran the skills reload"),
    ):
        result = await runner._handle_message(_make_event(typed))
    assert result is not None and new in result
    runner._execute_mcp_reload.assert_not_awaited()
    runner._run_agent.assert_not_called()


@pytest.mark.asyncio
async def test_heartbeat_answers_loop_rename_not_run():
    runner = _make_runner()
    runner._run_agent = AsyncMock(side_effect=AssertionError("retired command reached the agent"))
    result = await runner._handle_message(_make_event("/heartbeat every 10m check CI"))
    assert result is not None and "/loop" in result
    runner._run_agent.assert_not_called()
