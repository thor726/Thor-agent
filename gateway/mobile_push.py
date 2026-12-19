"""Thor Mobile push pairing: local pairing store + push relay client.

Thor Mobile (Android) pairs with this gateway over the API server
(``/api/mobile-push/*``). The phone hands over its FCM token once; this
module mints a random ``install_key``, registers ``{install_key, fcm_token,
prefs}`` with Thor's push relay, and keeps the pairing locally (mode 0600).
The install key never goes to the phone.

Wake calls are a private preview only: ``POST {relay}/v1/wake`` with the
install key as a Bearer token and a body of ``{kind, session_id?}`` — never
message content. The phone shows a generic notification and reads the real
content from this gateway when tapped.

Everything here is best-effort on the wake path: a missing pairing, an
unreachable relay or a rejected wake must never break a chat turn or a cron
delivery, so ``wake()`` swallows failures (logging only the kind/status,
never tokens or keys).
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

DEFAULT_RELAY_URL = "https://relay.thoragent.web.id"
USER_AGENT = "Thor-Agent"
WAKE_KINDS = ("message", "test", "cron")
_RELAY_TIMEOUT_SECONDS = 10
_MAX_PREFS_BYTES = 2048
_MAX_TOKEN_LEN = 4096
_MAX_DEVICE_NAME_LEN = 128
_MAX_SESSION_ID_LEN = 256

# Test override, mirroring gateway.pairing.PAIRING_DIR: ``None`` resolves the
# path fresh per call (profile scope), a patched Path wins.
PAIRING_FILE: Optional[Path] = None

_lock = threading.Lock()


class RelayError(Exception):
    """The push relay could not complete a request.

    ``status`` is the relay's HTTP status, or ``None`` when the relay was
    unreachable. The message is safe to surface to the paired phone: it never
    contains the install key or the FCM token.
    """

    def __init__(self, message: str, *, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


def pairing_file() -> Path:
    """Local pairing record path, resolved fresh (profile-scoped home)."""
    if PAIRING_FILE is not None:
        return PAIRING_FILE
    from thor_constants import get_thor_home

    return get_thor_home() / "mobile-push" / "pairing.json"


# -- Validation ----------------------------------------------------------------


def normalize_relay_url(raw: Any) -> Optional[str]:
    """Validate a relay base URL, or return ``None`` when unusable.

    HTTPS is required; plain HTTP is accepted only for loopback relays
    (local development / tests). Credentials, query and fragment are
    rejected so the install key can never leak into a URL.
    """
    if raw is None or raw == "":
        return DEFAULT_RELAY_URL
    if not isinstance(raw, str) or len(raw) > 512:
        return None
    parts = urlsplit(raw.strip())
    if parts.scheme not in ("https", "http") or not parts.hostname:
        return None
    if parts.username or parts.password or parts.query or parts.fragment:
        return None
    if parts.scheme == "http" and parts.hostname not in (
        "localhost",
        "127.0.0.1",
        "::1",
    ):
        return None
    path = parts.path.rstrip("/")
    return f"{parts.scheme}://{parts.netloc}{path}"


def validate_fcm_token(raw: Any) -> Optional[str]:
    if not isinstance(raw, str):
        return None
    token = raw.strip()
    if not (10 <= len(token) <= _MAX_TOKEN_LEN):
        return None
    if re.search(r"\s", token):
        return None
    return token


def validate_prefs(raw: Any) -> Optional[dict]:
    """Prefs are an opaque small JSON object owned by the phone.

    Known gates the server/relay honour: ``enabled`` plus one boolean per
    wake kind (``message`` / ``cron``). Anything else round-trips untouched.
    """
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


def validate_device_name(raw: Any) -> Optional[str]:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        return None
    name = re.sub(r"[\x00-\x1f\x7f]", "", raw).strip()
    return name[:_MAX_DEVICE_NAME_LEN]


def _prefs_allow(prefs: dict, kind: str) -> bool:
    if kind == "test":
        return True  # explicit user action from the phone
    if prefs.get("enabled") is False:
        return False
    return prefs.get(kind) is not False


# -- Local pairing store ---------------------------------------------------------


def load_pairing() -> Optional[dict]:
    """The stored pairing record, or ``None`` when unpaired/corrupt."""
    path = pairing_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if not data.get("install_key") or not data.get("relay_url"):
        return None
    return data


def _save_pairing(record: dict) -> None:
    from utils import atomic_json_write

    path = pairing_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    atomic_json_write(path, record, mode=0o600)


def _clear_pairing() -> None:
    try:
        pairing_file().unlink()
    except OSError:
        pass


def public_status(record: Optional[dict] = None) -> dict:
    """Pairing status safe to send to the phone (no key, no FCM token)."""
    if record is None:
        record = load_pairing()
    if not record:
        return {"paired": False, "relay_url": DEFAULT_RELAY_URL, "prefs": {}}
    return {
        "paired": True,
        "relay_url": record.get("relay_url") or DEFAULT_RELAY_URL,
        "device_name": record.get("device_name") or "",
        "prefs": record.get("prefs") or {},
        "paired_at": record.get("paired_at"),
    }


# -- Relay HTTP client -----------------------------------------------------------


def _relay_request(
    method: str,
    relay_url: str,
    path: str,
    *,
    body: Optional[dict] = None,
    install_key: Optional[str] = None,
) -> tuple[int, dict]:
    """One JSON request to the relay. Returns ``(status, payload)``.

    Raises :class:`RelayError` (status ``None``) when the relay is
    unreachable. HTTP error statuses are returned, not raised, so callers
    can tell "install gone" (404/410) from "relay broken" (5xx).
    """
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        f"{relay_url}{path}", data=data, method=method
    )
    request.add_header("User-Agent", USER_AGENT)
    request.add_header("Accept", "application/json")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    if install_key:
        request.add_header("Authorization", f"Bearer {install_key}")
    try:
        with urllib.request.urlopen(
            request, timeout=_RELAY_TIMEOUT_SECONDS
        ) as response:
            raw = response.read()
            return response.status, _decode_json(raw)
    except urllib.error.HTTPError as exc:
        return exc.code, _decode_json(exc.read())
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise RelayError("push relay unreachable") from exc


def _decode_json(raw: bytes) -> dict:
    try:
        data = json.loads(raw.decode("utf-8")) if raw else {}
    except (ValueError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _require_ok(status: int, what: str) -> None:
    if 200 <= status < 300:
        return
    raise RelayError(f"push relay rejected {what} (HTTP {status})", status=status)


# -- Pairing operations ------------------------------------------------------------


def pair(
    *, fcm_token: str, relay_url: str, device_name: str, prefs: dict
) -> dict:
    """Register this install with the relay and store the pairing locally.

    Re-pairing against the same relay reuses the existing install key (the
    relay upserts by key, so an FCM token refresh replaces the old token).
    Switching relays best-effort deletes the old install first.
    """
    with _lock:
        existing = load_pairing()
        install_key = None
        if existing and existing.get("relay_url") == relay_url:
            install_key = existing.get("install_key")
        elif existing:
            _delete_relay_install(existing)
        if not install_key:
            install_key = secrets.token_urlsafe(32)
        status, _ = _relay_request(
            "POST",
            relay_url,
            "/v1/installs",
            body={
                "install_key": install_key,
                "fcm_token": fcm_token,
                "prefs": prefs,
            },
        )
        _require_ok(status, "pairing")
        record = {
            "install_key": install_key,
            "relay_url": relay_url,
            "fcm_token": fcm_token,
            "device_name": device_name,
            "prefs": prefs,
            "paired_at": int(time.time()),
        }
        _save_pairing(record)
        return public_status(record)


def update_prefs(prefs: dict) -> dict:
    """Forward new prefs to the relay, then persist them locally."""
    with _lock:
        record = load_pairing()
        if not record:
            raise RelayError("not paired", status=409)
        status, _ = _relay_request(
            "PUT",
            record["relay_url"],
            "/v1/installs/prefs",
            body={"prefs": prefs},
            install_key=record["install_key"],
        )
        if status in (404, 410):
            _clear_pairing()
            raise RelayError("push install no longer exists", status=409)
        _require_ok(status, "prefs update")
        record["prefs"] = prefs
        _save_pairing(record)
        return public_status(record)


def _delete_relay_install(record: dict) -> bool:
    try:
        status, _ = _relay_request(
            "DELETE",
            record["relay_url"],
            "/v1/installs",
            install_key=record["install_key"],
        )
    except RelayError:
        return False
    return 200 <= status < 300 or status in (404, 410)


def unpair() -> dict:
    """Delete the relay install (best-effort) and the local pairing."""
    with _lock:
        record = load_pairing()
        relay_deleted = _delete_relay_install(record) if record else False
        _clear_pairing()
        return {"paired": False, "relay_deleted": relay_deleted}


# -- Wake --------------------------------------------------------------------------


def wake(kind: str, session_id: Optional[str] = None) -> bool:
    """Ask the relay to wake the paired phone. Never raises.

    The body carries only ``kind`` and an optional ``session_id`` — no
    message content ever leaves through the relay.
    """
    if kind not in WAKE_KINDS:
        return False
    try:
        record = load_pairing()
        if not record:
            return False
        if not _prefs_allow(record.get("prefs") or {}, kind):
            return False
        body: dict[str, Any] = {"kind": kind}
        if session_id:
            cleaned = re.sub(r"[\x00-\x1f\x7f]", "", str(session_id)).strip()
            if cleaned:
                body["session_id"] = cleaned[:_MAX_SESSION_ID_LEN]
        status, _ = _relay_request(
            "POST",
            record["relay_url"],
            "/v1/wake",
            body=body,
            install_key=record["install_key"],
        )
        if status in (404, 410):
            # Relay dropped the install (e.g. FCM token invalidated): the
            # local pairing is stale, clear it so status stays honest.
            with _lock:
                current = load_pairing()
                if current and current.get("install_key") == record.get(
                    "install_key"
                ):
                    _clear_pairing()
            logger.info("mobile push install gone at relay; pairing cleared")
            return False
        if not (200 <= status < 300):
            logger.warning("mobile push wake rejected: kind=%s HTTP %s", kind, status)
            return False
        return True
    except Exception:
        logger.warning("mobile push wake failed: kind=%s", kind, exc_info=True)
        return False


def wake_async(kind: str, session_id: Optional[str] = None) -> None:
    """Fire-and-forget wake on a daemon thread (turn/cron completion hooks)."""
    try:
        from agent.memory_provider import spawn_context_thread

        spawn_context_thread(
            wake, args=(kind, session_id), name="thor-mobile-push-wake"
        ).start()
    except Exception:
        logger.debug("mobile push wake thread failed to start", exc_info=True)
