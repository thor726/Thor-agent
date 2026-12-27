"""A write-capable MCP call whose reply was lost says it may already have run."""

import json
from types import SimpleNamespace

from tools import mcp_tool_handlers as handlers
from tools.mcp_lost_reply import reply_lost


class _SdkError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.error = SimpleNamespace(code=code, message=message)


def _sdk_error(code, message):
    return _SdkError(code, message)


def test_reply_lost_shapes():
    assert reply_lost(TimeoutError())
    assert reply_lost(InterruptedError())
    assert reply_lost(BrokenPipeError())
    assert reply_lost(_sdk_error(-32001, "Request 7 timed out"))
    assert reply_lost(_sdk_error(-32000, "Connection closed"))
    assert reply_lost(_sdk_error(-32700, "Failed to parse response"))
    assert reply_lost(_sdk_error(-32603, "Server returned an error response"), status=502)


def test_reply_lost_refusals_and_server_answers():
    assert not reply_lost(TimeoutError(), status=403)
    assert not reply_lost(_sdk_error(-32603, "Server returned an error response"), status=200)
    assert not reply_lost(_sdk_error(-32000, "database is locked"))
    assert not reply_lost(ValueError("bad argument"))


def _dispatch(exc, *, write_reply_lost):
    def call():
        async def _coro():
            raise exc
        return _coro()
    return json.loads(handlers._dispatch(
        "srv", SimpleNamespace(), "tools/call write", call, 5, (),
        lambda _exc: None, write_reply_lost=write_reply_lost))


def test_dispatch_reports_lost_write_reply(monkeypatch):
    monkeypatch.setattr(handlers._loop, "_run_on_mcp_loop",
                        lambda call, timeout: (_ for _ in ()).throw(TimeoutError("slow")))
    out = _dispatch(TimeoutError("slow"), write_reply_lost=lambda exc: reply_lost(exc))
    assert out["outcome_uncertain"] is True
    assert "may already have taken effect" in out["error"]
    assert "did NOT send it again" in out["error"]


def test_dispatch_read_only_failure_stays_plain(monkeypatch):
    monkeypatch.setattr(handlers._loop, "_run_on_mcp_loop",
                        lambda call, timeout: (_ for _ in ()).throw(TimeoutError("slow")))
    out = _dispatch(TimeoutError("slow"), write_reply_lost=lambda _exc: False)
    assert "outcome_uncertain" not in out


def test_dispatch_interrupted_write_says_may_have_run(monkeypatch):
    monkeypatch.setattr(handlers._loop, "_run_on_mcp_loop",
                        lambda call, timeout: (_ for _ in ()).throw(InterruptedError()))
    out = _dispatch(InterruptedError(), write_reply_lost=lambda exc: reply_lost(exc))
    assert out["outcome_uncertain"] is True
    assert "user sent a new message while it was running" in out["error"]


def test_dispatch_interrupted_before_send_stays_plain(monkeypatch):
    monkeypatch.setattr(handlers._loop, "_run_on_mcp_loop",
                        lambda call, timeout: (_ for _ in ()).throw(InterruptedError()))
    out = _dispatch(InterruptedError(), write_reply_lost=lambda _exc: False)
    assert out["error"] == "MCP call interrupted: user sent a new message"
