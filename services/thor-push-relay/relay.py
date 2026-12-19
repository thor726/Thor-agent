#!/usr/bin/env python3
"""Thor push relay: wakes Thor Mobile phones via FCM, nothing more.

The relay is deliberately dumb and content-free. A Thor gateway registers
an install (``install_key`` + FCM token + prefs); later it asks the relay
to wake that install with ``{kind, session_id?}``. The relay forwards an
FCM *data* message carrying only those two fields — message content never
passes through here, and the phone reads the real content from its own
gateway after the tap.

Storage: sqlite, one row per install. Only the SHA-256 hash of the
install key is stored, so a leaked database cannot wake anyone's phone.

FCM HTTP v1 credentials come from a service account JSON file named by
``FCM_SERVICE_ACCOUNT_FILE``. Without it the relay runs in dry-run mode:
wakes are logged (kind only) and ``GET /healthz`` reports
``fcm_configured: false``. That is the state before the operator creates
the Firebase project; pairing still works end to end.

Environment:
    FCM_SERVICE_ACCOUNT_FILE  path to the service account JSON (secret)
    RELAY_DB_PATH             sqlite path (default: ./relay.db)
    HOST / PORT               bind address (default: 0.0.0.0:8080)
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("thor-push-relay")

USER_AGENT = "Thor-Agent"
WAKE_KINDS = ("message", "test", "cron")
FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
_MAX_BODY_BYTES = 64 * 1024
_MAX_PREFS_BYTES = 2048
_MAX_TOKEN_LEN = 4096
_MAX_SESSION_ID_LEN = 256


def _hash_install_key(install_key: str) -> str:
    return hashlib.sha256(install_key.encode("utf-8")).hexdigest()


def _valid_install_key(raw: Any) -> Optional[str]:
    if not isinstance(raw, str):
        return None
    key = raw.strip()
    if not (32 <= len(key) <= 256) or re.search(r"\s", key):
        return None
    return key


def _valid_fcm_token(raw: Any) -> Optional[str]:
    if not isinstance(raw, str):
        return None
    token = raw.strip()
    if not (10 <= len(token) <= _MAX_TOKEN_LEN) or re.search(r"\s", token):
        return None
    return token


def _valid_prefs(raw: Any) -> Optional[dict]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        return None
    for key in raw:
        if not isinstance(key, str) or not (1 <= len(key) <= 64):
            return None
    try:
        encoded = json.dumps(raw)
    except (TypeError, ValueError):
        return None
    if len(encoded.encode("utf-8")) > _MAX_PREFS_BYTES:
        return None
    return dict(raw)


def _prefs_allow(prefs: dict, kind: str) -> bool:
    if kind == "test":
        return True  # explicit user action from the phone
    if prefs.get("enabled") is False:
        return False
    return prefs.get(kind) is not False


class TokenInvalid(Exception):
    """FCM says the registration token is dead; drop the install."""


class FcmError(Exception):
    """FCM rejected or could not be reached for a wake."""


class FcmSender:
    """FCM HTTP v1 sender using a service account (OAuth2 JWT bearer)."""

    def __init__(self, service_account: dict):
        self._project_id = service_account["project_id"]
        self._client_email = service_account["client_email"]
        self._private_key = service_account["private_key"]
        self._token_uri = service_account.get(
            "token_uri", "https://oauth2.googleapis.com/token"
        )
        self._access_token: Optional[str] = None
        self._access_token_expires = 0.0
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls) -> Optional[FcmSender]:
        path = os.environ.get("FCM_SERVICE_ACCOUNT_FILE", "").strip()
        if not path:
            return None
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            return cls(data)
        except (OSError, ValueError, KeyError, TypeError):
            logger.error(
                "FCM service account file unreadable/invalid; dry-run mode"
            )
            return None

    def _mint_access_token(self) -> str:
        now = int(time.time())
        header = {"alg": "RS256", "typ": "JWT"}
        claims = {
            "iss": self._client_email,
            "sub": self._client_email,
            "aud": self._token_uri,
            "iat": now,
            "exp": now + 3600,
            "scope": FCM_SCOPE,
        }

        def b64(payload: dict) -> str:
            raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

        signing_input = f"{b64(header)}.{b64(claims)}".encode("ascii")
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding

        key = serialization.load_pem_private_key(
            self._private_key.encode("utf-8"), password=None
        )
        signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
        assertion = (
            signing_input.decode("ascii")
            + "."
            + base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii")
        )
        body = urllib.parse.urlencode(
            {
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            }
        ).encode("utf-8")
        request = urllib.request.Request(self._token_uri, data=body, method="POST")
        request.add_header("User-Agent", USER_AGENT)
        request.add_header("Content-Type", "application/x-www-form-urlencoded")
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            raise FcmError("FCM auth token request failed") from exc
        token = payload.get("access_token")
        if not token:
            raise FcmError("FCM auth token missing in response")
        self._access_token = token
        self._access_token_expires = time.time() + int(
            payload.get("expires_in", 3600)
        ) - 60
        return token

    def _bearer(self) -> str:
        with self._lock:
            if self._access_token and time.time() < self._access_token_expires:
                return self._access_token
            return self._mint_access_token()

    def send(self, fcm_token: str, data: dict) -> None:
        """Send one data-only message. Raises TokenInvalid / FcmError."""
        url = (
            "https://fcm.googleapis.com/v1/projects/"
            f"{self._project_id}/messages:send"
        )
        body = json.dumps(
            {
                "message": {
                    "token": fcm_token,
                    "data": data,
                    "android": {"priority": "high"},
                }
            }
        ).encode("utf-8")
        request = urllib.request.Request(url, data=body, method="POST")
        request.add_header("User-Agent", USER_AGENT)
        request.add_header("Content-Type", "application/json")
        request.add_header("Authorization", f"Bearer {self._bearer()}")
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            if _is_token_invalid(exc.code, detail):
                raise TokenInvalid("FCM token invalid") from exc
            logger.warning("FCM send rejected: HTTP %s", exc.code)
            raise FcmError(f"FCM send rejected (HTTP {exc.code})") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise FcmError("FCM unreachable") from exc


def _is_token_invalid(status: int, detail: str) -> bool:
    """True when FCM's error means the registration token is dead."""
    try:
        error = json.loads(detail).get("error", {})
    except ValueError:
        return False
    codes = {
        d.get("errorCode")
        for d in error.get("details", [])
        if isinstance(d, dict)
    }
    if "UNREGISTERED" in codes or error.get("status") == "UNREGISTERED":
        return True
    message = str(error.get("message", "")).lower()
    return status == 400 and "registration token" in message


class RelayApp:
    """Transport-independent relay logic (unit-testable without HTTP)."""

    def __init__(self, db_path: str, sender: Optional[Any] = None):
        self._db_path = db_path
        self._sender = sender
        self._lock = threading.Lock()
        self._init_db()

    @property
    def fcm_configured(self) -> bool:
        return self._sender is not None

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        parent = Path(self._db_path).expanduser().parent
        if str(parent):
            parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS installs (
                    install_key_hash TEXT PRIMARY KEY,
                    fcm_token TEXT NOT NULL,
                    prefs TEXT NOT NULL DEFAULT '{}',
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                )
                """
            )

    # -- install CRUD ------------------------------------------------------

    def create_install(self, body: dict) -> tuple[int, dict]:
        install_key = _valid_install_key(body.get("install_key"))
        fcm_token = _valid_fcm_token(body.get("fcm_token"))
        prefs = _valid_prefs(body.get("prefs"))
        if install_key is None:
            return 400, {"error": "install_key is required"}
        if fcm_token is None:
            return 400, {"error": "fcm_token is required"}
        if prefs is None:
            return 400, {"error": "prefs must be a small JSON object"}
        now = int(time.time())
        key_hash = _hash_install_key(install_key)
        with self._lock, self._connect() as conn:
            # One phone, one install: a re-pair under a fresh key replaces
            # any older row holding the same FCM token.
            conn.execute(
                "DELETE FROM installs WHERE fcm_token = ?"
                " AND install_key_hash != ?",
                (fcm_token, key_hash),
            )
            conn.execute(
                """
                INSERT INTO installs
                    (install_key_hash, fcm_token, prefs, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(install_key_hash) DO UPDATE SET
                    fcm_token = excluded.fcm_token,
                    prefs = excluded.prefs,
                    updated_at = excluded.updated_at
                """,
                (key_hash, fcm_token, json.dumps(prefs), now, now),
            )
        return 201, {"ok": True}

    def _install_for_key(self, install_key: Optional[str]) -> Optional[sqlite3.Row]:
        if not install_key:
            return None
        with self._lock, self._connect() as conn:
            return conn.execute(
                "SELECT * FROM installs WHERE install_key_hash = ?",
                (_hash_install_key(install_key),),
            ).fetchone()

    def update_prefs(
        self, install_key: Optional[str], body: dict
    ) -> tuple[int, dict]:
        prefs = _valid_prefs(body.get("prefs"))
        if prefs is None or "prefs" not in body:
            return 400, {"error": "prefs must be a small JSON object"}
        row = self._install_for_key(install_key)
        if row is None:
            return 404, {"error": "install not found"}
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE installs SET prefs = ?, updated_at = ?"
                " WHERE install_key_hash = ?",
                (
                    json.dumps(prefs),
                    int(time.time()),
                    row["install_key_hash"],
                ),
            )
        return 200, {"ok": True, "prefs": prefs}

    def delete_install(self, install_key: Optional[str]) -> tuple[int, dict]:
        row = self._install_for_key(install_key)
        if row is None:
            return 404, {"error": "install not found"}
        with self._lock, self._connect() as conn:
            conn.execute(
                "DELETE FROM installs WHERE install_key_hash = ?",
                (row["install_key_hash"],),
            )
        return 200, {"ok": True}

    # -- wake ----------------------------------------------------------------

    def wake(self, install_key: Optional[str], body: dict) -> tuple[int, dict]:
        kind = body.get("kind")
        if kind not in WAKE_KINDS:
            return 400, {"error": "kind must be message, test or cron"}
        session_id = body.get("session_id")
        if session_id is not None:
            if not isinstance(session_id, str) or len(
                session_id
            ) > _MAX_SESSION_ID_LEN or re.search(r"[\x00-\x1f\x7f]", session_id):
                return 400, {"error": "session_id is invalid"}
        row = self._install_for_key(install_key)
        if row is None:
            return 404, {"error": "install not found"}
        try:
            prefs = json.loads(row["prefs"] or "{}")
        except ValueError:
            prefs = {}
        if not _prefs_allow(prefs, kind):
            return 200, {"ok": True, "skipped": "prefs"}
        data = {"kind": kind}
        if session_id:
            data["session_id"] = session_id
        if self._sender is None:
            logger.info("dry-run wake: kind=%s (FCM not configured)", kind)
            return 200, {"ok": True, "dry_run": True}
        try:
            self._sender.send(row["fcm_token"], data)
        except TokenInvalid:
            with self._lock, self._connect() as conn:
                conn.execute(
                    "DELETE FROM installs WHERE install_key_hash = ?",
                    (row["install_key_hash"],),
                )
            logger.info("removed install with invalid FCM token")
            return 410, {"ok": False, "error": "token_invalid"}
        except FcmError as exc:
            return 502, {"ok": False, "error": str(exc)}
        return 200, {"ok": True}

    def healthz(self) -> tuple[int, dict]:
        return 200, {"ok": True, "fcm_configured": self.fcm_configured}

    # -- routing ---------------------------------------------------------------

    def handle(
        self, method: str, path: str, install_key: Optional[str], body: dict
    ) -> tuple[int, dict]:
        if method == "GET" and path == "/healthz":
            return self.healthz()
        if method == "POST" and path == "/v1/installs":
            return self.create_install(body)
        if method == "PUT" and path == "/v1/installs/prefs":
            return self.update_prefs(install_key, body)
        if method == "DELETE" and path == "/v1/installs":
            return self.delete_install(install_key)
        if method == "POST" and path == "/v1/wake":
            return self.wake(install_key, body)
        return 404, {"error": "not found"}


def _bearer_key(headers: Any) -> Optional[str]:
    auth = headers.get("Authorization", "") if headers else ""
    if auth.startswith("Bearer "):
        return _valid_install_key(auth[len("Bearer "):])
    return None


def make_handler(app: RelayApp):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ThorPushRelay/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:
            logger.info("%s - %s", self.address_string(), fmt % args)

        def _dispatch(self, method: str) -> None:
            path = urllib.parse.urlsplit(self.path).path.rstrip("/") or "/"
            body: dict = {}
            length = int(self.headers.get("Content-Length") or 0)
            if length > _MAX_BODY_BYTES:
                return self._reply(413, {"error": "body too large"})
            if length:
                try:
                    parsed = json.loads(self.rfile.read(length).decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    return self._reply(400, {"error": "invalid JSON"})
                if not isinstance(parsed, dict):
                    return self._reply(
                        400, {"error": "body must be a JSON object"}
                    )
                body = parsed
            status, payload = app.handle(
                method, path, _bearer_key(self.headers), body
            )
            self._reply(status, payload)

        def _reply(self, status: int, payload: dict) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_POST(self) -> None:
            self._dispatch("POST")

        def do_PUT(self) -> None:
            self._dispatch("PUT")

        def do_DELETE(self) -> None:
            self._dispatch("DELETE")

    return Handler


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    db_path = os.environ.get("RELAY_DB_PATH", "relay.db")
    sender = FcmSender.from_env()
    app = RelayApp(db_path, sender=sender)
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer((host, port), make_handler(app))
    logger.info(
        "thor push relay on %s:%s (fcm_configured=%s)",
        host,
        port,
        app.fcm_configured,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
