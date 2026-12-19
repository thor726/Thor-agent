"""Tests for the Thor Mobile push endpoints (``/api/mobile-push/*``).

The relay is faked at ``gateway.mobile_push._relay_request`` so the whole
pairing lifecycle runs without network: pair registers with the relay and
stores the pairing locally (0600, install key never returned), prefs and
unpair forward to the relay, and wake bodies carry kind/session only.
"""

import json
import os
import stat

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway import mobile_push
from gateway.config import PlatformConfig
from gateway.platforms import api_server_mobile_push
from gateway.platforms.api_server import APIServerAdapter, cors_middleware

FCM_TOKEN = "fcm-token-0123456789abcdef"


class FakeRelay:
    """Records relay calls; answers like services/thor-push-relay."""

    def __init__(self):
        self.calls = []
        self.installs = {}
        self.fail = False

    def __call__(self, method, relay_url, path, *, body=None, install_key=None):
        self.calls.append(
            {
                "method": method,
                "relay_url": relay_url,
                "path": path,
                "body": body,
                "install_key": install_key,
            }
        )
        if self.fail:
            raise mobile_push.RelayError("push relay unreachable")
        if method == "POST" and path == "/v1/installs":
            self.installs[body["install_key"]] = body
            return 201, {"ok": True}
        if install_key not in self.installs:
            return 404, {"error": "install not found"}
        if method == "DELETE" and path == "/v1/installs":
            del self.installs[install_key]
            return 200, {"ok": True}
        return 200, {"ok": True}


@pytest.fixture
def fake_relay(tmp_path, monkeypatch):
    monkeypatch.setattr(mobile_push, "PAIRING_FILE", tmp_path / "pairing.json")
    relay = FakeRelay()
    monkeypatch.setattr(mobile_push, "_relay_request", relay)
    return relay


def _make_adapter(api_key: str = "") -> APIServerAdapter:
    extra = {"key": api_key} if api_key else {}
    return APIServerAdapter(PlatformConfig(enabled=True, extra=extra))


def _create_app(adapter: APIServerAdapter) -> web.Application:
    app = web.Application(middlewares=[cors_middleware])
    for method, path, handler in api_server_mobile_push._http_routes(adapter):
        app.router.add_route(method, path, handler)
    return app


async def _pair(cli, **overrides):
    body = {
        "fcm_token": FCM_TOKEN,
        "relay_url": "https://relay.example.test",
        "device_name": "Pixel",
        "prefs": {"message": True, "cron": True},
    }
    body.update(overrides)
    return await cli.post("/api/mobile-push/pair", json=body)


class TestPairing:
    @pytest.mark.asyncio
    async def test_pair_registers_and_stores_privately(self, fake_relay, tmp_path):
        app = _create_app(_make_adapter())
        async with TestClient(TestServer(app)) as cli:
            resp = await _pair(cli)
            assert resp.status == 200
            data = await resp.json()
            assert data["paired"] is True
            assert data["relay_url"] == "https://relay.example.test"
            assert data["prefs"] == {"message": True, "cron": True}
            # Neither secret is ever sent back to the phone.
            assert "install_key" not in data
            assert FCM_TOKEN not in json.dumps(data)

        register = fake_relay.calls[0]
        assert register["method"] == "POST"
        assert register["path"] == "/v1/installs"
        assert register["body"]["fcm_token"] == FCM_TOKEN
        install_key = register["body"]["install_key"]
        assert len(install_key) >= 32

        pairing_file = tmp_path / "pairing.json"
        stored = json.loads(pairing_file.read_text())
        assert stored["install_key"] == install_key
        if os.name == "posix":
            assert stat.S_IMODE(pairing_file.stat().st_mode) == 0o600

    @pytest.mark.asyncio
    async def test_status_unpaired_then_paired(self, fake_relay):
        app = _create_app(_make_adapter())
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.get("/api/mobile-push/status")
            assert (await resp.json())["paired"] is False
            await _pair(cli)
            resp = await cli.get("/api/mobile-push/status")
            data = await resp.json()
            assert data["paired"] is True
            assert data["device_name"] == "Pixel"

    @pytest.mark.asyncio
    async def test_repair_same_relay_reuses_install_key(self, fake_relay):
        app = _create_app(_make_adapter())
        async with TestClient(TestServer(app)) as cli:
            await _pair(cli)
            await _pair(cli, fcm_token="fcm-token-refreshed-0123456789")
        keys = [c["body"]["install_key"] for c in fake_relay.calls]
        assert keys[0] == keys[1]
        assert len(fake_relay.installs) == 1

    @pytest.mark.asyncio
    async def test_pair_validation(self, fake_relay):
        app = _create_app(_make_adapter())
        async with TestClient(TestServer(app)) as cli:
            resp = await _pair(cli, fcm_token="")
            assert resp.status == 400
            resp = await _pair(cli, relay_url="http://relay.example.test")
            assert resp.status == 400  # plain http off-loopback refused
            resp = await _pair(cli, prefs=["not", "a", "dict"])
            assert resp.status == 400
        assert fake_relay.calls == []

    @pytest.mark.asyncio
    async def test_pair_relay_unreachable_is_502_and_unpaired(
        self, fake_relay, tmp_path
    ):
        fake_relay.fail = True
        app = _create_app(_make_adapter())
        async with TestClient(TestServer(app)) as cli:
            resp = await _pair(cli)
            assert resp.status == 502
        assert not (tmp_path / "pairing.json").exists()

    @pytest.mark.asyncio
    async def test_auth_required(self, fake_relay):
        app = _create_app(_make_adapter(api_key="gateway-secret"))
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.get("/api/mobile-push/status")
            assert resp.status == 401
            resp = await cli.get(
                "/api/mobile-push/status",
                headers={"Authorization": "Bearer gateway-secret"},
            )
            assert resp.status == 200


class TestPrefsTestUnpair:
    @pytest.mark.asyncio
    async def test_prefs_forwarded_to_relay(self, fake_relay):
        app = _create_app(_make_adapter())
        async with TestClient(TestServer(app)) as cli:
            await _pair(cli)
            resp = await cli.put(
                "/api/mobile-push/prefs", json={"prefs": {"cron": False}}
            )
            assert resp.status == 200
            assert (await resp.json())["prefs"] == {"cron": False}
        put = fake_relay.calls[-1]
        assert put["method"] == "PUT"
        assert put["path"] == "/v1/installs/prefs"
        assert put["body"] == {"prefs": {"cron": False}}
        assert put["install_key"] in fake_relay.installs

    @pytest.mark.asyncio
    async def test_prefs_when_unpaired_is_409(self, fake_relay):
        app = _create_app(_make_adapter())
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.put(
                "/api/mobile-push/prefs", json={"prefs": {"cron": False}}
            )
            assert resp.status == 409

    @pytest.mark.asyncio
    async def test_test_wake_carries_kind_only(self, fake_relay):
        app = _create_app(_make_adapter())
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post("/api/mobile-push/test")
            assert resp.status == 409
            await _pair(cli)
            resp = await cli.post("/api/mobile-push/test")
            assert resp.status == 200
            assert (await resp.json()) == {"ok": True, "kind": "test"}
        wake = fake_relay.calls[-1]
        assert wake["path"] == "/v1/wake"
        assert wake["body"] == {"kind": "test"}

    @pytest.mark.asyncio
    async def test_unpair_deletes_relay_install_and_local(
        self, fake_relay, tmp_path
    ):
        app = _create_app(_make_adapter())
        async with TestClient(TestServer(app)) as cli:
            await _pair(cli)
            resp = await cli.delete("/api/mobile-push/pair")
            assert resp.status == 200
            data = await resp.json()
            assert data == {"paired": False, "relay_deleted": True}
            resp = await cli.get("/api/mobile-push/status")
            assert (await resp.json())["paired"] is False
        assert fake_relay.installs == {}
        assert not (tmp_path / "pairing.json").exists()


class TestWakeCore:
    def test_wake_body_has_no_message_content(self, fake_relay):
        mobile_push.pair(
            fcm_token=FCM_TOKEN,
            relay_url="https://relay.example.test",
            device_name="Pixel",
            prefs={},
        )
        assert mobile_push.wake("message", session_id="sess-1") is True
        wake = fake_relay.calls[-1]
        assert wake["body"] == {"kind": "message", "session_id": "sess-1"}

    def test_wake_respects_prefs_and_unpaired(self, fake_relay):
        assert mobile_push.wake("message") is False  # unpaired: no-op
        mobile_push.pair(
            fcm_token=FCM_TOKEN,
            relay_url="https://relay.example.test",
            device_name="Pixel",
            prefs={"message": False},
        )
        calls_before = len(fake_relay.calls)
        assert mobile_push.wake("message") is False
        assert len(fake_relay.calls) == calls_before
        assert mobile_push.wake("cron") is True

    def test_wake_clears_pairing_when_install_gone(self, fake_relay, tmp_path):
        mobile_push.pair(
            fcm_token=FCM_TOKEN,
            relay_url="https://relay.example.test",
            device_name="Pixel",
            prefs={},
        )
        fake_relay.installs.clear()  # relay dropped it (token invalid)
        assert mobile_push.wake("message") is False
        assert mobile_push.load_pairing() is None
