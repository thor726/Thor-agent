"""Resilience contracts: saved tools never hold up a start, a down server fails at once,
and unattended reconnects never open an interactive sign-in."""

import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

import tools.mcp_tool as mcp
from tools import mcp_tool_discovery as discovery
from tools import mcp_tool_handlers as handlers
from tools import mcp_tool_loop as loop


@pytest.fixture(autouse=True)
def _reset_state():
    saved = (dict(mcp._servers), dict(mcp._lazy_server_configs),
             dict(mcp._lazy_server_fingerprints), dict(mcp._lazy_server_tool_names),
             set(mcp._server_connecting), set(mcp._saved_tool_server_keys),
             dict(mcp._server_connect_errors))
    yield
    (mcp._servers, mcp._lazy_server_configs, mcp._lazy_server_fingerprints,
     mcp._lazy_server_tool_names, mcp._server_connecting,
     mcp._saved_tool_server_keys, mcp._server_connect_errors) = (
        dict(saved[0]), dict(saved[1]), dict(saved[2]), dict(saved[3]),
        set(saved[4]), set(saved[5]), dict(saved[6]))


def _entry():
    return {"fingerprint": "abc", "tools": [{"name": "t", "description": "d",
            "inputSchema": {"type": "object", "properties": {}}}], "utility_tools": []}


def test_saved_tools_register_before_eager_connect_for_non_lazy():
    config = {"srv": {"command": "x", "args": []}}
    order = []
    with patch("tools.mcp_tool._MCP_AVAILABLE", True), \
         patch("tools.mcp_schema_cache.config_fingerprint", return_value="abc"), \
         patch("tools.mcp_schema_cache.get_cached_entry", return_value=_entry()), \
         patch("tools.mcp_tool_registration._register_from_cache_sync",
               side_effect=lambda *a: order.append("saved") or ["mcp_srv_t"]), \
         patch("tools.mcp_tool_loop._ensure_mcp_loop"), \
         patch("tools.mcp_tool_loop._run_on_mcp_loop",
               side_effect=lambda *a, **k: order.append("connect")):
        discovery.register_mcp_servers(config)
    assert order == ["saved", "connect"]
    assert "srv" in mcp._saved_tool_server_keys


def test_offer_saved_tools_only_unknown_servers_are_waited_for(monkeypatch):
    monkeypatch.setattr(discovery._config, "_load_mcp_config", lambda: {
        "known": {"command": "x"}, "fresh": {"command": "y"}})
    with patch("tools.mcp_schema_cache.config_fingerprint", return_value="abc"), \
         patch("tools.mcp_schema_cache.get_cached_entry",
               side_effect=lambda name, fp: _entry() if name == "known" else None), \
         patch("tools.mcp_tool_registration._register_from_cache_sync",
               side_effect=lambda name, cfg, entry: mcp._lazy_server_configs.__setitem__(name, cfg)
               or mcp._lazy_server_fingerprints.__setitem__(name, "abc") or ["mcp_known_t"]):
        unknown = discovery.offer_saved_tools()
    assert unknown == ["fresh"]
    assert "known" in mcp._saved_tool_server_keys


def test_saved_tools_go_when_disabled_or_config_changed(monkeypatch):
    mcp._lazy_server_configs["gone"] = {"command": "x"}
    mcp._lazy_server_tool_names["gone"] = ["mcp_gone_t"]
    mcp._lazy_server_configs["changed"] = {"command": "x"}
    mcp._lazy_server_fingerprints["changed"] = "old"
    mcp._lazy_server_tool_names["changed"] = ["mcp_changed_t"]
    monkeypatch.setattr(discovery._config, "_load_mcp_config",
                        lambda: {"changed": {"command": "z"}})
    with patch("tools.mcp_schema_cache.config_fingerprint", return_value="new"), \
         patch("tools.mcp_schema_cache.get_cached_entry", return_value=None), \
         patch("tools.mcp_tool_registration._deregister_mcp_tool_all_scopes") as dereg:
        unknown = discovery.offer_saved_tools()
    assert "gone" not in mcp._lazy_server_configs
    assert "changed" not in mcp._lazy_server_configs
    assert dereg.call_count == 2
    assert unknown == ["changed"]


def test_empty_saved_list_is_known_not_unknown(monkeypatch):
    monkeypatch.setattr(discovery._config, "_load_mcp_config",
                        lambda: {"empty": {"command": "x"}})
    empty = {"fingerprint": "abc", "tools": [], "utility_tools": []}
    with patch("tools.mcp_schema_cache.config_fingerprint", return_value="abc"), \
         patch("tools.mcp_schema_cache.get_cached_entry", return_value=empty):
        unknown = discovery.offer_saved_tools()
    assert unknown == []
    assert "empty" in mcp._lazy_server_configs


def test_wait_for_discovery_does_not_wait_for_saved_server(monkeypatch):
    from thor_cli import mcp_startup
    release = threading.Event()
    thread = threading.Thread(target=release.wait, daemon=True)
    thread.start()
    monkeypatch.setattr(mcp_startup, "_current_home_thread", lambda: thread)
    monkeypatch.setattr(mcp_startup, "start_deferred_mcp_discovery_now", lambda: None)
    with patch("tools.mcp_tool_discovery.offer_saved_tools", return_value=[]):
        started = time.monotonic()
        mcp_startup.wait_for_mcp_discovery(timeout=30.0)
    assert time.monotonic() - started < 1.0
    release.set()


def test_unknown_server_wait_is_capped_at_five_seconds(monkeypatch):
    from thor_cli import mcp_startup
    monkeypatch.setattr(mcp_startup, "_resolve_discovery_timeout", lambda *a, **k: 15.0)
    with patch("thor_cli.config.read_raw_config", return_value={}):
        assert mcp_startup._unknown_wait_limit(None, single_query=True) == 5.0
    with patch("thor_cli.config.read_raw_config",
               return_value={"mcp_single_query_discovery_timeout": 15.0}):
        assert mcp_startup._unknown_wait_limit(None, single_query=True) == 15.0


class _FakeServer:
    def __init__(self, *, http, down=False, ever=True, park=None, auth_park=None):
        self.session = None
        self._down = down
        self._ever_connected = ever
        self._park_reason = park
        self._auth_park = auth_park
        self._http = http
        self._connect_failure_seq = 0
        self._reconnect_event = threading.Event()

    def _is_http(self):
        return self._http


def _acquire(monkeypatch, server):
    waits = []
    monkeypatch.setattr(discovery, "_get_connected_server_for_call", lambda name: server)
    monkeypatch.setattr(handlers._loop, "_wait_for_server_session_ready",
                        lambda srv, timeout, max_failed_attempts=None: waits.append(
                            (timeout, max_failed_attempts)) or False)
    return handlers._acquire_call_server("srv", 30.0), waits


def test_down_remote_fails_at_once(monkeypatch):
    (_server, error), waits = _acquire(monkeypatch, _FakeServer(http=True, down=True))
    assert error is not None
    assert waits == []


def test_down_local_gets_one_second(monkeypatch):
    (_server, error), waits = _acquire(monkeypatch, _FakeServer(http=False, down=True))
    assert error is not None
    assert waits == [(1.0, 1)]


def test_healthy_between_sessions_keeps_five_until_first_failure(monkeypatch):
    (_server, error), waits = _acquire(monkeypatch, _FakeServer(http=True, down=False))
    assert error is not None
    assert waits == [(5.0, 1)]


def test_first_connect_in_flight_gets_about_a_second_in_chat(monkeypatch):
    (_server, error), waits = _acquire(
        monkeypatch, _FakeServer(http=True, down=False, ever=False))
    assert error is not None
    assert waits == [(1.0, 1)]


def test_auth_parked_call_says_run_thor_mcp_login(monkeypatch):
    server = _FakeServer(http=True, down=True, park="permanent", auth_park=(object(), "stamp"))
    (_server, error), _waits = _acquire(monkeypatch, server)
    assert "thor mcp login srv" in str(error)


def test_refused_call_marks_down_and_fails_at_once(monkeypatch):
    srv = _FakeServer(http=True, down=False)
    monkeypatch.setattr(handlers, "_lookup_reconnectable_server", lambda name, **k: srv)
    result = handlers._handle_refused(
        "srv", ConnectionRefusedError(111, "refused"), lambda: None, "tool call")
    assert srv._down is True
    assert srv._reconnect_event.is_set()
    assert "nothing was sent" in str(result)
    assert handlers._handle_refused("srv", RuntimeError("boom"), lambda: None, "x") is None


def test_wait_ends_at_second_failed_attempt():
    srv = SimpleNamespace(session=None, _ready=threading.Event(), _connect_failure_seq=0)

    def fail_twice():
        time.sleep(0.3)
        srv._connect_failure_seq = 1
        time.sleep(0.3)
        srv._connect_failure_seq = 2

    threading.Thread(target=fail_twice, daemon=True).start()
    started = time.monotonic()
    assert loop._wait_for_server_session_ready(srv, timeout=15.0, max_failed_attempts=2) is False
    assert time.monotonic() - started < 3.0


def test_late_refusal_exits_via_rebuilt_session():
    ready = threading.Event()
    ready.set()
    srv = SimpleNamespace(session=None, _ready=ready, _connect_failure_seq=0)

    def rebuild_then_refuse():
        time.sleep(0.3)
        srv.session = object()
        srv._connect_failure_seq = 2

    threading.Thread(target=rebuild_then_refuse, daemon=True).start()
    assert loop._wait_for_server_session_ready(srv, timeout=15.0, max_failed_attempts=2) is True


def test_reconnect_permission_flags():
    srv = SimpleNamespace(_reconnect_event=threading.Event(),
                          _user_reconnect_requested=False,
                          _call_reconnect_interactive=False)
    assert loop._signal_reconnect(srv) is True
    assert srv._user_reconnect_requested is False
    assert srv._call_reconnect_interactive is False
    assert loop._signal_reconnect(srv, user_requested=True) is True
    assert srv._user_reconnect_requested is True
    assert loop._signal_reconnect(srv) is True
    assert srv._user_reconnect_requested is True


@pytest.mark.no_isolate
def test_unattended_reconnect_and_idle_check_never_open_sign_in(monkeypatch, tmp_path):
    monkeypatch.setenv("THOR_HOME", str(tmp_path))
    from tools import mcp_tool
    from tools.mcp_oauth import _is_interactive, force_interactive_oauth
    from tools.mcp_tool import MCPServerTask

    monkeypatch.setattr(mcp_tool, "_MIN_KEEPALIVE_INTERVAL", 0.01)
    monkeypatch.setattr(mcp_tool, "_DEFAULT_KEEPALIVE_INTERVAL", 0.01)
    attempts: list = []
    probes: list = []

    class _Task(MCPServerTask):
        def _is_http(self):
            return True

        def _deregister_tools(self):
            self._registered_tool_names = []

        async def _keepalive_probe(self):
            probes.append(_is_interactive())
            raise RuntimeError("sign-in revoked")

        async def _run_http(self, config):
            attempts.append(_is_interactive())
            if len(attempts) == 1:
                self.session = object()
                self._ever_connected = True
                self._ready.set()
                return await self._wait_for_lifecycle_event()
            self.session = object()
            await self._wait_for_lifecycle_event()
            return "shutdown"

    async def _scenario():
        with force_interactive_oauth():
            task = _Task("srv")
            run_task = asyncio.ensure_future(task.run({"url": "https://example.invalid/mcp"}))
            for _ in range(400):
                await asyncio.sleep(0.01)
                if len(attempts) >= 2:
                    break
            await task.shutdown()
            await asyncio.wait_for(run_task, timeout=5)

    asyncio.run(_scenario())
    assert attempts[0] is True
    assert probes and probes[0] is False
    assert len(attempts) >= 2 and attempts[1] is False


@pytest.mark.no_isolate
def test_user_requested_reconnect_keeps_sign_in(monkeypatch, tmp_path):
    monkeypatch.setenv("THOR_HOME", str(tmp_path))
    from tools.mcp_oauth import _is_interactive, force_interactive_oauth
    from tools.mcp_tool import MCPServerTask

    attempts: list = []

    class _Task(MCPServerTask):
        def _is_http(self):
            return False

        def _deregister_tools(self):
            self._registered_tool_names = []

        async def _run_stdio(self, config):
            attempts.append(_is_interactive())
            if len(attempts) == 1:
                self.session = object()
                self._ever_connected = True
                self._ready.set()
                loop._signal_reconnect(self, user_requested=True)
                return await self._wait_for_lifecycle_event()
            self.session = object()
            await self._wait_for_lifecycle_event()
            return "shutdown"

    async def _scenario():
        with force_interactive_oauth():
            task = _Task("srv")
            run_task = asyncio.ensure_future(task.run({"command": "x"}))
            for _ in range(400):
                await asyncio.sleep(0.01)
                if len(attempts) >= 2:
                    break
            await task.shutdown()
            await asyncio.wait_for(run_task, timeout=5)

    asyncio.run(_scenario())
    assert len(attempts) >= 2 and attempts[1] is True


def test_failed_attempt_spends_call_permission_not_user(monkeypatch, tmp_path):
    monkeypatch.setenv("THOR_HOME", str(tmp_path))
    from tools.mcp_tool import MCPServerTask
    from tools.mcp_tool_server_run import _RetryBudget

    task = MCPServerTask("srv")
    task._ever_connected = True
    task._user_reconnect_requested = True
    task._call_reconnect_interactive = True
    monkeypatch.setattr(task, "_backoff_sleep", AsyncMock())
    asyncio.run(task._on_transport_error(RuntimeError("refused"), _RetryBudget()))
    assert task._down is True
    assert task._connect_failure_seq == 1
    assert task._call_reconnect_interactive is False
    assert task._user_reconnect_requested is True
