"""The production gateway dial retries a slow first handshake (rc.9 §3).

Same root cause as the test-helper fix (``tests.gateway.fixtures.
local_recovery_probe.websocket``): in CI run 46798858870 the tests that dial
through ``thor_cli.gateway_client.connect_gateway`` failed with
``GatewayClientError: Gateway connection failed; no local fallback`` — the
single 10 s ``open_timeout`` fired while the just-started daemon was still
warming up (measured first-dial latency 4.5-7.0 s under moderate load; warm
dials 0.1-0.3 s). The CLI's own redial path hit the same wall
(``test_a_redial_to_a_restarted_gateway_and_slash_new_reread_the_plugin_commands``).

These tests pin the retry contract against a stub gateway: the first TCP
connection is held without answering (past a 0.5 s ``open_timeout``) while
later ones reach a real WS server speaking ``thor-gateway-v1``.
"""
import pytest

from tests.gateway.test_local_recovery_probe import ControlServer, StallingProxy, stub_ws_backend
from thor_cli.gateway_client import connect_gateway
from thor_cli.gateway_runtime import GatewayEndpoint


def _endpoint(proxy_port):
    return GatewayEndpoint(
        profile_id="test-profile", instance_id="test-instance", authority_epoch=1,
        runtime_protocol=1, api_origin=f"http://127.0.0.1:{proxy_port}",
        supervisor="none", capabilities=frozenset(), control_home=None)


@pytest.mark.asyncio
async def test_connect_gateway_redials_after_a_stalled_first_handshake(tmp_path, monkeypatch):
    """First dial stalls past open_timeout; the retry attaches to the gateway."""
    home = tmp_path / "state"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("THOR_HOME", str(home))
    backend, backend_port = await stub_ws_backend()
    try:
        async with StallingProxy(backend_port, stall=1) as proxy:
            with ControlServer(home):
                async with connect_gateway(_endpoint(proxy.port)) as client:
                    assert client.websocket.subprotocol == "thor-gateway-v1"
                    await client.websocket.ping()
    finally:
        backend.close()
        await backend.wait_closed()


@pytest.mark.asyncio
async def test_connect_gateway_redial_mints_a_fresh_ticket_per_attempt(tmp_path, monkeypatch):
    """A stalled first handshake must not burn the retry's ticket (rc.17b WS 403).

    The ticket is single-use with a 30 s TTL: reusing the first attempt's
    ticket on the retry 403s when it was redeemed by the stalled attempt or
    outlived (3 attempts x 10 s open_timeout + backoff = 31.5 s). Each dial
    attempt mints a fresh one. Red on base (one mint), green after the fix.
    """
    home = tmp_path / "state"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("THOR_HOME", str(home))
    from thor_cli import gateway_client

    minted = []
    real_session_ticket = gateway_client._session_ticket

    def _recording_session_ticket(*args, **kwargs):
        ticket = real_session_ticket(*args, **kwargs)
        minted.append(ticket)
        return ticket

    monkeypatch.setattr(gateway_client, "_session_ticket", _recording_session_ticket)
    backend, backend_port = await stub_ws_backend()
    try:
        async with StallingProxy(backend_port, stall=1) as proxy:
            with ControlServer(home):
                async with connect_gateway(_endpoint(proxy.port)) as client:
                    assert client.websocket.subprotocol == "thor-gateway-v1"
                    await client.websocket.ping()
    finally:
        backend.close()
        await backend.wait_closed()
    # The stub ControlServer returns the constant "test-ticket", so the mint
    # COUNT is the proof: one mint per dial attempt, not distinct values.
    assert len(minted) == 2


@pytest.mark.asyncio
async def test_connect_gateway_still_fails_when_every_handshake_stalls(tmp_path, monkeypatch):
    """A dead/silent gateway must still fail (retry must not mask it)."""
    home = tmp_path / "state"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("THOR_HOME", str(home))
    backend, backend_port = await stub_ws_backend()
    try:
        async with StallingProxy(backend_port, stall=99) as proxy:
            with ControlServer(home):
                with pytest.raises(Exception, match="Gateway connection failed"):
                    async with connect_gateway(_endpoint(proxy.port)):
                        pass
    finally:
        backend.close()
        await backend.wait_closed()
