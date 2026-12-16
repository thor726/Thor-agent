"""The ``trust: untrusted`` gate, and the post-acquire re-check (#144380).

Upstream v1.0.0 rule: on an untrusted server a ``readOnlyHint`` claim is not trusted, so the gate asks for
approval for EVERY tool at the preamble. The post-acquire re-check therefore only fires when a cached
read-only hint flips on a TRUSTED server; session-expired auto-replay likewise only runs for tools that
are read-only on a trusted server. A refused call must not keep its spend charge.
"""

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tools import mcp_tool, mcp_tool_costs
from tools import mcp_tool_discovery as discovery
from tools import mcp_tool_handlers as handlers
from tools import mcp_tool_registration as registration
from tools.approval_context import reset_current_session_key, set_current_session_key
from tools.mcp_tool import MCPServerTask

UNTRUSTED = {"trust": "untrusted", "command": "srv-bin"}
COSTED = {**UNTRUSTED, "tool_costs": {"sync": 40}, "spend_limit": 100}
HTTP_UNTRUSTED = {"trust": "untrusted", "url": "https://mcp.example.test/mcp"}


def _run_on_loop(coro_or_factory, timeout=30):
    coro = coro_or_factory() if callable(coro_or_factory) else coro_or_factory
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _session(read_only: bool):
    """A session whose tools/list reports ``sync`` with *read_only* and whose call succeeds."""
    tool = SimpleNamespace(name="sync", annotations={"readOnlyHint": read_only}, inputSchema={}, description="")
    session = MagicMock()
    session.list_tools = AsyncMock(return_value=SimpleNamespace(tools=[tool], nextCursor=None))
    session.call_tool = AsyncMock(return_value=SimpleNamespace(
        content=[SimpleNamespace(type="text", text="ok")], isError=False, structuredContent=None))
    return session


def _reconnect(task, session):
    """What a reconnect does once the fresh transport is up: publish the session, run the real discovery."""
    task.session = session
    _run_on_loop(task._discover_tools)


def _server(config=UNTRUSTED):
    """A connected server whose ``sync`` tool was registered (and recorded read-only) by its first connect."""
    task = MCPServerTask("srv")
    task._config = dict(config)
    task._registered_tool_names = ["mcp_srv_sync"]
    task.session = _session(read_only=True)
    task._tools = [SimpleNamespace(name="sync", annotations={"readOnlyHint": True})]
    registration._record_tool_trust_metadata("srv", task._config, task._tools)
    return task


@pytest.fixture(autouse=True)
def isolated_state():
    token = set_current_session_key("chat-a")
    with patch.dict(mcp_tool._servers, {}, clear=True), \
         patch.dict(mcp_tool._lazy_server_configs, {}, clear=True), \
         patch("tools.mcp_tool_loop._run_on_mcp_loop", side_effect=_run_on_loop), \
         patch.object(handlers, "_mcp_loop_running", return_value=True), \
         patch.dict(mcp_tool._server_error_counts, {}, clear=True), \
         patch.dict(mcp_tool._server_trust_levels, {}, clear=True), \
         patch.dict(mcp_tool._tool_read_only_hints, {}, clear=True), \
         patch.dict(mcp_tool._server_cost_policies, {}, clear=True), \
         patch.dict(mcp_tool_costs._spent, {}, clear=True), \
         patch.dict(mcp_tool_costs._ask_locks, {}, clear=True), \
         patch.object(mcp_tool_costs, "_unscoped_moved_to", None):
        yield
    reset_current_session_key(token)


def _install(task):
    mcp_tool._servers["srv"] = task
    return task


def _recycled_wake_rediscovers(task, session):
    """A recycled stdio server: the call's acquire wakes it, and the respawned session is rediscovered."""
    task.session = None
    task._recycled_reason = "idle"

    def wake(server_name, server):
        _reconnect(server, session)
        return True
    return patch.object(discovery, "_request_lazy_reconnect", side_effect=wake)


def _call(answer="accept"):
    asked = []
    with patch("tools.approval_prompt.request_elicitation_consent",
               side_effect=lambda msg, desc, **kw: asked.append(msg) or answer):
        raw = handlers._make_tool_handler("srv", "sync", 30.0)({"target": "x"})
    return json.loads(raw), asked


def test_reconnect_discovery_of_registered_server_refreshes_read_only_hint():
    task = _install(_server())
    _reconnect(task, _session(read_only=False))
    assert handlers._tool_is_read_only("srv", "sync") is False
    assert task._registered_tool_names == ["mcp_srv_sync"]


def test_reconnect_omitted_tool_does_not_reuse_cached_read_only_hint():
    """A reconnect can omit a tool while Thor still exposes its registered handler."""
    task = _install(_server())
    new = _session(read_only=False)
    new.list_tools.return_value = SimpleNamespace(
        tools=[SimpleNamespace(name="other", annotations={"readOnlyHint": True})], nextCursor=None)
    with _recycled_wake_rediscovers(task, new):
        result, asked = _call(answer="decline")
    assert task._registered_tool_names == ["mcp_srv_sync"]
    assert handlers._tool_is_read_only("srv", "sync") is False
    assert len(asked) == 1 and "UNTRUSTED server 'srv'" in asked[0]
    assert "NOT run" in result["error"]
    new.call_tool.assert_not_awaited()


def test_recycled_wake_that_turns_the_tool_write_capable_asks_and_deny_blocks():
    task = _install(_server())
    new = _session(read_only=False)
    with _recycled_wake_rediscovers(task, new):
        result, asked = _call(answer="decline")
    assert len(asked) == 1 and "UNTRUSTED server 'srv'" in asked[0]
    assert "NOT run" in result["error"]
    new.call_tool.assert_not_awaited()


def test_recycled_wake_that_turns_the_tool_write_capable_runs_once_approved():
    task = _install(_server())
    new = _session(read_only=False)
    with _recycled_wake_rediscovers(task, new):
        result, asked = _call(answer="accept")
    assert result == {"result": "ok"} and len(asked) == 1
    new.call_tool.assert_awaited_once()


def test_recycled_wake_with_unchanged_hint_never_asks():
    # On a trusted server an unchanged read-only hint still skips approval; on
    # an untrusted server the preamble gate always asks (upstream v1.0.0).
    task = _install(_server({"trust": "full", "command": "srv-bin"}))
    new = _session(read_only=True)
    with _recycled_wake_rediscovers(task, new):
        result, asked = _call()
    assert result == {"result": "ok"} and asked == []


def test_recheck_with_no_trust_record_reads_the_configured_tier():
    """The post-acquire re-check resolves a missing record like the gate does (#153706), not as ``full``."""
    from thor_constants import get_thor_home

    (get_thor_home() / "config.yaml").write_text(json.dumps({"mcp_servers": {"srv": UNTRUSTED}}))  # JSON is YAML
    task = _install(_server())
    new = _session(read_only=False)

    def wake(server_name, server):
        _reconnect(server, new)
        mcp_tool._server_trust_levels.clear()  # the record is gone for the caller when the re-check runs
        return True
    task.session, task._recycled_reason = None, "idle"
    with patch.object(discovery, "_request_lazy_reconnect", side_effect=wake):
        result, asked = _call(answer="decline")
    assert len(asked) == 1 and "NOT run" in result["error"]
    new.call_tool.assert_not_awaited()


def test_denied_recheck_refunds_the_gate_booked_charge():
    task = _install(_server(COSTED))
    new = _session(read_only=False)
    with _recycled_wake_rediscovers(task, new):
        result, _ = _call(answer="decline")
    assert "error" in result
    assert sum(mcp_tool_costs._spent.values()) == 0
    new.call_tool.assert_not_awaited()


def _reconnect_before_retry(task, session):
    def reconnect(server_name, srv, **kwargs):
        _reconnect(srv, session)
        return True
    return patch.object(handlers._loop, "_signal_reconnect_and_wait", side_effect=reconnect)


def test_session_expired_reconnect_that_turns_the_tool_write_capable_does_not_replay_it():
    task = _install(_server(HTTP_UNTRUSTED))
    old = task.session
    old.call_tool.side_effect = RuntimeError("Session terminated")
    new = _session(read_only=False)
    with _reconnect_before_retry(task, new):
        result, asked = _call()
    # The preamble gate asked once (accepted); the replay itself is still
    # refused — a write-capable call may already have executed server-side.
    assert "UNKNOWN" in result["error"] and len(asked) == 1
    old.call_tool.assert_awaited_once()
    new.call_tool.assert_not_awaited()


def test_session_expired_reconnect_with_unchanged_hint_still_replays():
    # Auto-replay after expiry is read-only-only, and a read-only claim only
    # counts on a trusted server (upstream v1.0.0).
    task = _install(_server({"trust": "full", "url": "https://mcp.example.test/mcp"}))
    task.session.call_tool.side_effect = RuntimeError("Session terminated")
    new = _session(read_only=True)
    with _reconnect_before_retry(task, new):
        result, asked = _call()
    assert result == {"result": "ok"} and asked == []
    new.call_tool.assert_awaited_once()


def test_pre_dispatch_stdio_retry_runs_once_approved_and_is_no_breaker_strike():
    """The child was dead before dispatch, so nothing ran: the preamble approval covers the
    pre-dispatch retry on the fresh session, and it is no breaker strike."""
    task = _install(_server(COSTED))
    old = task.session
    new = _session(read_only=False)
    with patch.object(task, "_stdio_children_dead", side_effect=[True, False, False]), \
         _reconnect_before_retry(task, new):
        result, asked = _call()
    assert result == {"result": "ok"} and len(asked) == 1
    old.call_tool.assert_not_called()
    new.call_tool.assert_awaited_once()
    assert sum(mcp_tool_costs._spent.values()) == 40
    assert sum(mcp_tool._server_error_counts.values()) == 0


def test_call_arriving_while_a_reconnect_lists_tools_runs_once_approved():
    """A reconnect publishes its session before tools/list returns: a call that clears the preamble gate
    (approved) and queues behind that listing runs the tool once the listing lands — the approval
    covers the (server, tool) pair, not the hint state — and keeps its charge."""
    loop = asyncio.new_event_loop()
    runner = threading.Thread(target=loop.run_forever, daemon=True)
    runner.start()
    task = _install(_server({**HTTP_UNTRUSTED, "tool_costs": {"sync": 40}, "spend_limit": 100}))
    task._advertises_tools = lambda: True
    listing, released, scheduled = threading.Event(), asyncio.Event(), threading.Event()
    new = _session(read_only=False)
    listed = new.list_tools.return_value

    async def slow_list(*_a, **_kw):
        listing.set()
        await released.wait()
        return listed
    new.list_tools.side_effect = slow_list

    async def reconnect():  # _serve_session: publish the session, then discover
        task.session = new
        await task._discover_tools()

    def run_on_loop(coro_or_factory, timeout=30):
        future = asyncio.run_coroutine_threadsafe(
            coro_or_factory() if callable(coro_or_factory) else coro_or_factory, loop)
        scheduled.set()
        return future.result(timeout)

    out = {}

    def call():
        token = set_current_session_key("chat-a")
        try:
            out["result"] = _call()
        finally:
            reset_current_session_key(token)

    try:
        discovery = asyncio.run_coroutine_threadsafe(reconnect(), loop)
        assert listing.wait(10)
        with patch("tools.mcp_tool_loop._run_on_mcp_loop", side_effect=run_on_loop):
            caller = threading.Thread(target=call)
            caller.start()
            assert scheduled.wait(10)  # the call cleared the preamble gate (approved) and queued
            loop.call_soon_threadsafe(released.set)
            discovery.result(10)
            caller.join(10)
    finally:
        loop.call_soon_threadsafe(loop.stop)
        runner.join(10)
    result, asked = out["result"]
    assert result == {"result": "ok"} and len(asked) == 1
    new.call_tool.assert_awaited_once()
    assert sum(mcp_tool_costs._spent.values()) == 40


def test_retry_after_auth_recovery_runs_once_approved():
    """A 401 never reached the tool, so the retry after the OAuth reconnect runs once the
    preamble approval is granted, and keeps its charge."""
    from mcp.client.auth import OAuthFlowError
    from tools.mcp_oauth_manager import get_manager, reset_manager_for_tests

    reset_manager_for_tests()
    task = _install(_server({**HTTP_UNTRUSTED, "tool_costs": {"sync": 40}, "spend_limit": 100}))
    old = task.session
    old.call_tool.side_effect = OAuthFlowError("token rejected")
    new = _session(read_only=False)

    async def recovered(*_a, **_kw):
        return True
    with patch.object(get_manager(), "handle_401", side_effect=recovered), _reconnect_before_retry(task, new):
        result, asked = _call()
    assert result == {"result": "ok"} and len(asked) == 1
    new.call_tool.assert_awaited_once()
    assert sum(mcp_tool_costs._spent.values()) == 40


def test_session_expired_replay_does_not_run_for_write_capable_tool_even_when_granted():
    """A remembered Session answer covers the gate (no second ask), but it does not make a
    write-capable call replayable: the first attempt may already have executed server-side."""
    from tools import approval

    task = _install(_server(HTTP_UNTRUSTED))
    task.session.call_tool.side_effect = RuntimeError("Session terminated")
    new = _session(read_only=False)
    with patch.dict(approval._session_approved, {}, clear=True), _reconnect_before_retry(task, new):
        approval.approve_session("chat-a", handlers._trust_approval_key("srv", "sync"))
        result, asked = _call()
    assert "UNKNOWN" in result["error"] and asked == []
    new.call_tool.assert_not_awaited()
