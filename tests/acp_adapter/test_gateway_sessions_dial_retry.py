"""The ACP ``viewer()`` dial retries a slow first handshake (rc.9 §3).

``viewer()`` (``tests.acp_adapter.test_gateway_sessions``) is the shared
dial for the ACP adapter tests: 15 handshake-timeout rows in CI run
46798858870 go through it (``test_gateway_editor_wire``,
``test_gateway_editor_clarify``, ``test_gateway_editor_mcp_held``,
``test_gateway_model_pick_provider``, ``test_gateway_sessions``,
``test_gateway_wire_controls`` and more). Same root cause as the other two
dial fixes — the first handshake after the daemon reports ``ready`` is slow
while it warms up (measured 4.5-7.0 s under moderate load; warm dials
0.1-0.3 s) and a single 10 s attempt leaves almost no headroom on a loaded
runner. ``viewer()`` now dials through the product retry helper
(``thor_cli.gateway_client._dial_gateway_ws``).

These tests pin the contract against a stub gateway whose first handshake
stalls past the open_timeout, with a fake ``daemon`` tuple (no real daemon).
"""
import pytest

from tests.acp_adapter.test_gateway_sessions import viewer
from tests.gateway.test_local_recovery_probe import ControlServer, StallingProxy, stub_ws_backend


def _daemon(home, proxy_port):
    return (home, {"api_origin": f"http://127.0.0.1:{proxy_port}",
                   "instance_id": "test-instance"}, None, None)


@pytest.mark.asyncio
async def test_viewer_redials_after_a_stalled_first_handshake(tmp_path):
    """First dial stalls past open_timeout; the retry attaches to the gateway."""
    home = tmp_path / "state"
    home.mkdir(mode=0o700)
    backend, backend_port = await stub_ws_backend()
    try:
        async with StallingProxy(backend_port, stall=1) as proxy:
            with ControlServer(home):
                async with viewer(_daemon(home, proxy.port)) as client:
                    assert client.websocket.subprotocol == "thor-gateway-v1"
                    await client.websocket.ping()
    finally:
        backend.close()
        await backend.wait_closed()


@pytest.mark.asyncio
async def test_viewer_still_fails_when_every_handshake_stalls(tmp_path):
    """A dead/silent gateway must still fail (retry must not mask it)."""
    home = tmp_path / "state"
    home.mkdir(mode=0o700)
    backend, backend_port = await stub_ws_backend()
    try:
        async with StallingProxy(backend_port, stall=99) as proxy:
            with ControlServer(home):
                with pytest.raises(TimeoutError):
                    async with viewer(_daemon(home, proxy.port)):
                        pass
    finally:
        backend.close()
        await backend.wait_closed()
