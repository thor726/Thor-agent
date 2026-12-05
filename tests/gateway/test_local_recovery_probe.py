"""The shared live-gateway dial retries a slow first handshake (rc.9 §3).

Regression: in CI (run 46798858870) 121 gateway-live tests failed with
``TimeoutError: timed out during opening handshake`` — the websockets
``open_timeout`` default (10 s) fired on the FIRST dial after the daemon
reported ``ready``. Local measurement (probe, VM under load): spawn->ready
32.7/39.4/33.9 s, first WS dial 5.81/7.02/4.49 s, warm dials 0.11-0.29 s.
The daemon IS alive; the first handshake is just slow while it warms up, and
a single 10 s attempt leaves almost no headroom on a loaded runner.

``tests.gateway.fixtures.local_recovery_probe.websocket`` therefore re-dials
a live-but-slow gateway (bounded attempts, same per-attempt budget) instead
of failing the test on the first stall. These tests pin that contract with a
stub gateway: the first TCP connection is held without answering (past a
0.5 s ``open_timeout``) while later ones reach a real WS server.
"""
import asyncio
import json
import socket
import threading
from pathlib import Path

import pytest
from websockets.asyncio.server import serve as ws_serve

from tests.gateway.fixtures.local_recovery_probe import websocket


class ControlServer:
    """AF_UNIX ``session-ticket`` server for one home (what ``control()`` dials).

    The socket itself lives in a short ``/tmp`` dir (AF_UNIX paths cap at
    ~107 chars and the pytest tmp path alone is longer); the home carries
    the ``gateway.sock.path`` pointer at it, exactly like a real daemon:
    ``<tmp>/thor-gw-<home-hash>/control.sock``, pointer and socket both
    0600 so the product client's private-node checks accept them.
    """

    def __init__(self, home: Path):
        import os
        import shutil
        import tempfile

        from gateway.control_socket import _home_hash

        self._home = home
        self._shutil = shutil
        parent = tempfile.mkdtemp(prefix="rc9-ctl-")
        self._dir = os.path.join(parent, f"thor-gw-{_home_hash(home)}")
        os.mkdir(self._dir, 0o700)
        self._path = Path(self._dir) / "control.sock"
        pointer = home / "gateway.sock.path"
        pointer.write_text(str(self._path), encoding="utf-8")
        os.chmod(pointer, 0o600)
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.bind(str(self._path))
        os.chmod(self._path, 0o600)
        self._sock.listen(8)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                probe.connect(str(self._path))
        except OSError:
            pass
        self._thread.join(timeout=5)
        self._sock.close()
        import os

        self._shutil.rmtree(os.path.dirname(self._dir), ignore_errors=True)
        return False

    def _run(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(2)
                try:
                    data = conn.recv(4096)
                except OSError:
                    continue
                if not data:
                    continue
                try:
                    request = json.loads(data.split(b"\n", 1)[0])
                except (ValueError, UnicodeDecodeError):
                    request = {}
                params = request.get("params", {}) if isinstance(request, dict) else {}
                # Echo the ticket grant the product client checks: profile_id,
                # instance_id, runtime_protocol and the protocol/id envelope.
                result = {"ticket": "test-ticket", "runtime_protocol": 1,
                          "profile_id": params.get("profile_id", "test-profile"),
                          "instance_id": params.get("instance_id", "test-instance")}
                reply = json.dumps({"ok": True, "protocol": 1, "id": request.get("id", 1),
                                    "result": result}).encode() + b"\n"
                try:
                    conn.sendall(reply)
                except OSError:
                    pass


class StallingProxy:
    """TCP proxy to a real WS server that holds the first *stall* connections
    open without answering (so the client's open_timeout fires), then relays."""

    def __init__(self, backend_port: int, stall: int):
        self._backend_port = backend_port
        self._stall = stall
        self._seen = 0
        self._server = None
        self._release = asyncio.Event()

    async def __aenter__(self):
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc):
        self._release.set()
        self._server.close()
        await self._server.wait_closed()
        return False

    @property
    def port(self):
        return self._server.sockets[0].getsockname()[1]

    async def _handle(self, reader, writer):
        self._seen += 1
        if self._seen <= self._stall:
            # Hold without answering: the dial's open_timeout fires. The
            # stand-in blocks on an Event the test sets at teardown (HX013:
            # a stand-in that must hang blocks on an Event, never a sleep).
            await self._release.wait()
            return
        backend_reader, backend_writer = await asyncio.open_connection(
            "127.0.0.1", self._backend_port)
        async def _pump(src, dst):
            try:
                while True:
                    chunk = await src.read(65536)
                    if not chunk:
                        break
                    dst.write(chunk)
                    await dst.drain()
            except (OSError, asyncio.CancelledError):
                pass
            finally:
                try:
                    dst.close()
                except OSError:
                    pass
        await asyncio.gather(_pump(reader, backend_writer), _pump(backend_reader, writer))


async def stub_ws_backend():
    async def _handler(ws):
        try:
            async for _ in ws:
                pass
        except Exception:
            pass
    server = await ws_serve(_handler, "127.0.0.1", 0, subprotocols=["thor-gateway-v1"])
    return server, server.sockets[0].getsockname()[1]


@pytest.mark.asyncio
async def test_websocket_redials_after_a_stalled_first_handshake(tmp_path):
    """First dial stalls past open_timeout; the helper's retry reaches the gateway."""
    home = tmp_path / "state"
    home.mkdir(mode=0o700)
    backend, backend_port = await stub_ws_backend()
    try:
        async with StallingProxy(backend_port, stall=1) as proxy:
            with ControlServer(home):
                desc = {"api_origin": f"http://127.0.0.1:{proxy.port}", "instance_id": "test-instance"}
                ws = await websocket(home, desc, open_timeout=0.5)
                try:
                    assert ws.subprotocol == "thor-gateway-v1"
                    await ws.ping()  # the connection is live, not just accepted
                finally:
                    await ws.close()
    finally:
        backend.close()
        await backend.wait_closed()


@pytest.mark.asyncio
async def test_websocket_redial_mints_a_fresh_ticket_per_attempt(tmp_path, monkeypatch):
    """A stalled first handshake must not burn the retry's ticket (rc.17b WS 403).

    The fixture dials through ``_RetryingWebSocketConnect``: a fresh
    single-use ticket per attempt, so a retry after a stalled first handshake
    never reuses the ticket the first attempt may have burned or outlived.
    Red on base (one mint), green after the fix.
    """
    home = tmp_path / 'state'
    home.mkdir(mode=0o700)
    import tests.gateway.fixtures.local_recovery_probe as probe_fixture

    minted = []
    real_control = probe_fixture.control

    def _recording_control(home_arg, verb, params=None):
        result = real_control(home_arg, verb, params)
        if verb == 'session-ticket':
            minted.append(result['ticket'])
        return result

    monkeypatch.setattr(probe_fixture, 'control', _recording_control)
    backend, backend_port = await stub_ws_backend()
    try:
        async with StallingProxy(backend_port, stall=1) as proxy:
            with ControlServer(home):
                desc = {'api_origin': f'http://127.0.0.1:{proxy.port}', 'instance_id': 'test-instance'}
                ws = await websocket(home, desc, open_timeout=0.5)
                try:
                    assert ws.subprotocol == "thor-gateway-v1"
                    await ws.ping()
                finally:
                    await ws.close()
    finally:
        backend.close()
        await backend.wait_closed()
    # The stub ControlServer returns the constant "test-ticket", so the mint
    # COUNT is the proof: one mint per dial attempt, not distinct values.
    assert len(minted) == 2


@pytest.mark.asyncio
async def test_websocket_redials_as_an_async_context_manager(tmp_path):
    """Same retry contract via ``async with`` (the style ``probe()`` uses)."""
    home = tmp_path / "state"
    home.mkdir(mode=0o700)
    backend, backend_port = await stub_ws_backend()
    try:
        async with StallingProxy(backend_port, stall=1) as proxy:
            with ControlServer(home):
                desc = {"api_origin": f"http://127.0.0.1:{proxy.port}", "instance_id": "test-instance"}
                async with websocket(home, desc, open_timeout=0.5) as ws:
                    assert ws.subprotocol == "thor-gateway-v1"
                    await ws.ping()
    finally:
        backend.close()
        await backend.wait_closed()


@pytest.mark.asyncio
async def test_websocket_still_fails_when_every_handshake_stalls(tmp_path):
    """A dead/silent gateway must still fail (retry must not mask it)."""
    home = tmp_path / "state"
    home.mkdir(mode=0o700)
    backend, backend_port = await stub_ws_backend()
    try:
        async with StallingProxy(backend_port, stall=99) as proxy:
            with ControlServer(home):
                desc = {"api_origin": f"http://127.0.0.1:{proxy.port}", "instance_id": "test-instance"}
                with pytest.raises(TimeoutError):
                    await websocket(home, desc, open_timeout=0.5)
    finally:
        backend.close()
        await backend.wait_closed()
