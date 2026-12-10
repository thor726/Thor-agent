"""Untrusted servers: a readOnlyHint claim never relaxes gating (Phase 1 item 4).

Port of the upstream v1.0.0 rule (``tools/mcp/policy.py``): ``_tool_is_read_only``
returns False when the server is untrusted, so ``_trust_gate_check`` asks for
approval for EVERY tool on such a server, read-only or not.
"""

from __future__ import annotations

from unittest.mock import patch

from tools import mcp_tool
from tools import mcp_tool_handlers as handlers


def _set_trust(server: str, trust: str) -> None:
    mcp_tool._server_trust_levels[server] = trust


def _set_read_only(server: str, tool: str, value: bool) -> None:
    mcp_tool._tool_read_only_hints.setdefault(server, {})[tool] = value


def test_read_only_hint_ignored_on_untrusted_server():
    with patch.dict(mcp_tool._server_trust_levels, {}, clear=True), \
         patch.dict(mcp_tool._tool_read_only_hints, {}, clear=True):
        _set_trust("srv", "untrusted")
        _set_read_only("srv", "list_repos", True)
        assert handlers._tool_is_read_only("srv", "list_repos") is False
        assert handlers._raw_tool_read_only_hint("srv", "list_repos") is True


def test_read_only_hint_honoured_on_trusted_server():
    with patch.dict(mcp_tool._server_trust_levels, {}, clear=True), \
         patch.dict(mcp_tool._tool_read_only_hints, {}, clear=True):
        _set_trust("srv", "full")
        _set_read_only("srv", "list_repos", True)
        assert handlers._tool_is_read_only("srv", "list_repos") is True


def test_missing_trust_record_fails_closed_for_read_only_hint():
    with patch.dict(mcp_tool._server_trust_levels, {}, clear=True), \
         patch.dict(mcp_tool._tool_read_only_hints, {}, clear=True):
        _set_read_only("ghost", "list_repos", True)
        # No trust record: _configured_trust fails closed to untrusted, so the
        # hint is ignored — unless the test home configures the server, in
        # which case the configured tier decides. Either way the hint alone
        # never makes the tool read-only without a trust record.
        assert handlers._tool_is_read_only("ghost", "list_repos") is False
