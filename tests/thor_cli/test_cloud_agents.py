"""``GET /api/cloud/agents``: retired with the Thor Portal.

Cloud agents lived on the Portal (``GET /api/agents``); ThorHub has no cloud-agents API, so the
route fails honestly with 409 ``portal_retired`` instead of hitting a dead host — signed in or
not. The 409 (never 401) matters: every dashboard client reads a 401 as its own session being
refused, which would send a no-auth Webapp user to the Webapp sign-in page instead of telling
them the feature is retired (``thor_cli/cloud_agents.py``).

A real HTTP server stands in for the Portal only as a tripwire: nothing may contact it.
"""

import base64
import json
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


def _jwt() -> str:
    def b64(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return ".".join([b64({"alg": "none"}), b64({"sub": "user-1", "exp": int(time.time()) + 3600}), "sig"])


@pytest.fixture
def portal():
    seen: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append({"path": self.path, "auth": self.headers.get("Authorization", "")})
            self._send(200, {"agents": []})

        def _send(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server, seen, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture
def client(tmp_path, monkeypatch, portal):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from thor_cli.web_routers import status

    home = tmp_path / "thor"
    home.mkdir()
    monkeypatch.setenv("THOR_HOME", str(home))
    monkeypatch.setenv("THOR_SHARED_AUTH_DIR", str(tmp_path / "shared"))
    monkeypatch.setenv("THOR_PORTAL_BASE_URL", portal[2])
    expires = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    token = _jwt()
    (home / "auth.json").write_text(json.dumps({"version": 1, "active_provider": "nous", "providers": {"nous": {
        "portal_base_url": portal[2], "client_id": "thor-cli", "token_type": "Bearer",
        "access_token": token, "refresh_token": "rt", "expires_at": expires, "obtained_at": expires,
        "agent_key": token, "agent_key_expires_at": expires}}}))
    app = FastAPI()
    app.include_router(status.router)
    return TestClient(app), token


def _assert_retired(response, portal):
    # Not 401: that status means "your dashboard session was refused" to every dashboard client.
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == {
        "code": "portal_retired",
        "message": "Cloud agents are unavailable on ThorHub — the Thor Portal is retired.",
    }
    assert portal[1] == [], "the retired route must not contact the Portal at all"


def test_signed_in_install_gets_portal_retired_not_the_agent_list(client, portal):
    http, _token = client
    _assert_retired(http.get("/api/cloud/agents"), portal)


def test_org_selection_is_gone_with_the_portal(client, portal):
    http, _token = client
    _assert_retired(http.get("/api/cloud/agents?org=a"), portal)


def test_signed_out_install_gets_the_same_retirement_not_a_sign_in_prompt(client, tmp_path, portal):
    http, _token = client
    (tmp_path / "thor" / "auth.json").unlink()
    _assert_retired(http.get("/api/cloud/agents"), portal)


def test_discover_raises_the_retirement_error():
    from thor_cli.cloud_agents import PORTAL_SIGNIN_STATUS, CloudAgentsError, discover

    with pytest.raises(CloudAgentsError) as excinfo:
        discover()
    assert excinfo.value.status == PORTAL_SIGNIN_STATUS == 409
    assert excinfo.value.code == "portal_retired"
    assert "Thor Portal is retired" in str(excinfo.value)
