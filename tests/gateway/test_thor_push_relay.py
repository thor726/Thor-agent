"""Tests for services/thor-push-relay with a fake FCM sender.

Covers install registration (hashed key storage, token-refresh upsert),
Bearer-authenticated prefs/delete/wake, prefs gating, dry-run mode without
Firebase credentials, and install removal when FCM rejects the token.
"""

import hashlib
import importlib.util
import sqlite3
from pathlib import Path

import pytest

_RELAY_PATH = (
    Path(__file__).resolve().parents[2]
    / "services"
    / "thor-push-relay"
    / "relay.py"
)
_spec = importlib.util.spec_from_file_location("thor_push_relay", _RELAY_PATH)
relay = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(relay)

INSTALL_KEY = "install-key-0123456789abcdef0123456789"
FCM_TOKEN = "fcm-token-0123456789abcdef"


class FakeSender:
    def __init__(self, error=None):
        self.sent = []
        self.error = error

    def send(self, fcm_token, data):
        if self.error is not None:
            raise self.error
        self.sent.append((fcm_token, data))


@pytest.fixture
def sender():
    return FakeSender()


@pytest.fixture
def app(tmp_path, sender):
    return relay.RelayApp(str(tmp_path / "relay.db"), sender=sender)


def _create(app, **overrides):
    body = {
        "install_key": INSTALL_KEY,
        "fcm_token": FCM_TOKEN,
        "prefs": {"message": True, "cron": True},
    }
    body.update(overrides)
    return app.handle("POST", "/v1/installs", None, body)


class TestInstalls:
    def test_create_and_wake(self, app, sender):
        status, _ = _create(app)
        assert status == 201
        status, payload = app.handle(
            "POST",
            "/v1/wake",
            INSTALL_KEY,
            {"kind": "message", "session_id": "sess-1"},
        )
        assert status == 200
        assert payload == {"ok": True}
        assert sender.sent == [
            (FCM_TOKEN, {"kind": "message", "session_id": "sess-1"})
        ]

    def test_install_key_stored_hashed(self, app, tmp_path):
        _create(app)
        conn = sqlite3.connect(tmp_path / "relay.db")
        rows = conn.execute(
            "SELECT install_key_hash, fcm_token FROM installs"
        ).fetchall()
        assert rows == [
            (hashlib.sha256(INSTALL_KEY.encode()).hexdigest(), FCM_TOKEN)
        ]

    def test_create_validation(self, app):
        status, _ = _create(app, install_key="short")
        assert status == 400
        status, _ = _create(app, fcm_token="")
        assert status == 400
        status, _ = _create(app, prefs=["nope"])
        assert status == 400

    def test_token_refresh_upserts_same_key(self, app, sender):
        _create(app)
        _create(app, fcm_token="fcm-token-refreshed-0123456789")
        app.handle("POST", "/v1/wake", INSTALL_KEY, {"kind": "test"})
        assert sender.sent[-1][0] == "fcm-token-refreshed-0123456789"

    def test_same_token_new_key_replaces_old_install(self, app):
        _create(app)
        other_key = "other-key-0123456789abcdef0123456789ab"
        _create(app, install_key=other_key)
        status, _ = app.handle("POST", "/v1/wake", INSTALL_KEY, {"kind": "test"})
        assert status == 404
        status, _ = app.handle("POST", "/v1/wake", other_key, {"kind": "test"})
        assert status == 200

    def test_prefs_update_and_delete_require_install(self, app):
        status, _ = app.handle(
            "PUT", "/v1/installs/prefs", INSTALL_KEY, {"prefs": {}}
        )
        assert status == 404
        _create(app)
        status, payload = app.handle(
            "PUT",
            "/v1/installs/prefs",
            INSTALL_KEY,
            {"prefs": {"cron": False}},
        )
        assert status == 200
        assert payload["prefs"] == {"cron": False}
        status, _ = app.handle("DELETE", "/v1/installs", INSTALL_KEY, {})
        assert status == 200
        status, _ = app.handle("POST", "/v1/wake", INSTALL_KEY, {"kind": "test"})
        assert status == 404


class TestWake:
    def test_wake_requires_known_install_and_kind(self, app):
        _create(app)
        status, _ = app.handle("POST", "/v1/wake", None, {"kind": "test"})
        assert status == 404
        status, _ = app.handle("POST", "/v1/wake", INSTALL_KEY, {"kind": "bogus"})
        assert status == 400

    def test_prefs_gate_message_and_cron_but_not_test(self, app, sender):
        _create(app, prefs={"enabled": True, "cron": False})
        status, payload = app.handle(
            "POST", "/v1/wake", INSTALL_KEY, {"kind": "cron"}
        )
        assert (status, payload) == (200, {"ok": True, "skipped": "prefs"})
        assert sender.sent == []
        status, _ = app.handle("POST", "/v1/wake", INSTALL_KEY, {"kind": "test"})
        assert status == 200
        assert len(sender.sent) == 1

    def test_invalid_token_removes_install(self, tmp_path):
        sender = FakeSender(error=relay.TokenInvalid("dead token"))
        app = relay.RelayApp(str(tmp_path / "relay.db"), sender=sender)
        _create(app)
        status, payload = app.handle(
            "POST", "/v1/wake", INSTALL_KEY, {"kind": "message"}
        )
        assert status == 410
        assert payload["error"] == "token_invalid"
        status, _ = app.handle("POST", "/v1/wake", INSTALL_KEY, {"kind": "test"})
        assert status == 404

    def test_fcm_failure_is_502_and_keeps_install(self, tmp_path):
        sender = FakeSender(error=relay.FcmError("FCM unreachable"))
        app = relay.RelayApp(str(tmp_path / "relay.db"), sender=sender)
        _create(app)
        status, _ = app.handle("POST", "/v1/wake", INSTALL_KEY, {"kind": "test"})
        assert status == 502
        sender.error = None
        status, _ = app.handle("POST", "/v1/wake", INSTALL_KEY, {"kind": "test"})
        assert status == 200


class TestDryRun:
    def test_healthz_and_wake_without_fcm(self, tmp_path):
        app = relay.RelayApp(str(tmp_path / "relay.db"), sender=None)
        status, payload = app.handle("GET", "/healthz", None, {})
        assert status == 200
        assert payload == {"ok": True, "fcm_configured": False}
        _create(app)
        status, payload = app.handle(
            "POST", "/v1/wake", INSTALL_KEY, {"kind": "test"}
        )
        assert status == 200
        assert payload == {"ok": True, "dry_run": True}

    def test_healthz_with_fcm(self, app):
        _, payload = app.handle("GET", "/healthz", None, {})
        assert payload == {"ok": True, "fcm_configured": True}
