"""SessionTokenProvider — the deployment session token as a first-class credential.

Gated mode (non-loopback bind) demands a registered ``DashboardAuthProvider`` and verifies
every bearer / WS ``?token=`` through ``verify_session``. The nix/agenix deployment story
(``backend.sessionTokenFile`` → ``THOR_DASHBOARD_SESSION_TOKEN=file:<path>``) provisions
exactly one shared secret — the same token the Desktop's "Session token" connection field
presents — but until now nothing vouched for it in gated mode, so a token-only deployment
was forced through the interactive provider prompt into basic-auth credentials it never
asked for. This provider closes that gap: it registers whenever the session token is
provisioned (and not explicitly disabled), and ``verify_session`` constant-time-compares
the presented credential against it. Both auth legs the Desktop uses — the REST
``Authorization: Bearer`` path and the ``/api/ws`` ``?token=`` upgrade credential — run
through that seam, so one provisioned token authorizes both.

It is deliberately NOT an interactive login: no login-page button, no cookies, no refresh.
A browser visiting a token-gated dashboard sees a note pointing at the deployment's
credential channel instead of a dead sign-in link. ``POST /auth/session-token-exchange`` trades the token once for a derived
cookie session (the exchange itself is one-use; the standing bearer/header
legs keep working for Desktop unless ``dashboard.session_token_auth.one_use:
true`` burns the token everywhere after the exchange). Disable with
``dashboard.session_token_auth.enabled: false`` in config.yaml (the env var itself is the
opt-in; it is a credential, so there is deliberately no new env var for the toggle).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Optional

from thor_cli.dashboard_auth import (
    DashboardAuthProvider, RefreshExpiredError, Session)
from plugins.dashboard_auth._shared import (
    NonInteractiveMixin, SkipRegistration, load_config_section, register_provider)

logger = logging.getLogger(__name__)
_TAG = "dashboard-auth-session-token"

# The verifier re-derives an expiry on every verify (the credential itself never
# expires — rotation is replacing the env var / secret file), so this only bounds
# how long anything that ever minted a cookie from a verified session would keep it.
_SESSION_HORIZON_SECONDS = 24 * 60 * 60

LAST_SKIP_REASON: str = ""


def _resolve_provisioned_token() -> str:
    """The exact token ``web_server`` serves under: env value, or the contents of a
    ``file:``-prefixed path (BOM-tolerant, same reader). Raises ``SystemExit`` for an
    unreadable/empty token file — ``register`` maps that to a skip so plugin discovery
    never dies for a sibling provider's misconfiguration."""
    from thor_cli.web_server_session_token import resolve_session_token

    return resolve_session_token()


def _load_session_token_auth_section() -> dict:
    return load_config_section(logger, _TAG, "dashboard", "session_token_auth")


def _opt_out() -> bool:
    """``dashboard.session_token_auth.enabled: false`` disables the provider. There is no
    env toggle: the enabling side of this switch IS ``THOR_DASHBOARD_SESSION_TOKEN``, a
    credential; behaviour belongs in config.yaml."""
    section = _load_session_token_auth_section()
    return str(section.get("enabled", True)).strip().lower() in ("0", "false", "no", "off")


def _settings() -> dict:
    """Resolve SessionTokenProvider kwargs; raises ``SkipRegistration`` when the token is
    not provisioned, the provider is disabled, or the token file is unreadable (the file
    resolver's ``SystemExit`` — a deployment misconfiguration must not crash plugin
    discovery for every sibling plugin)."""
    if not os.environ.get("THOR_DASHBOARD_SESSION_TOKEN", "").strip():
        raise SkipRegistration(
            "THOR_DASHBOARD_SESSION_TOKEN is not set. Provision it (a literal token, or "
            "'file:<path>' pointing at a secret-manager-decrypted token file) to let the "
            "deployment session token authorize the gated dashboard.")
    if _opt_out():
        raise SkipRegistration(
            "dashboard.session_token_auth.enabled is false; the deployment session token "
            "does not authenticate the gated dashboard.")
    try:
        token = _resolve_provisioned_token()
    except SystemExit as exc:
        raise SkipRegistration(str(exc), level="error") from exc
    if len(token) < 32:
        logger.warning(
            "%s: the provisioned session token is short (%d chars); use a "
            "`secrets.token_urlsafe(32)`-shaped value for a deployment credential.",
            _TAG, len(token))
    section = _load_session_token_auth_section()
    one_use = str(section.get("one_use", False)).strip().lower() in ("1", "true", "yes", "on")
    return {"token": token, "one_use": one_use}


class SessionTokenProvider(NonInteractiveMixin, DashboardAuthProvider):
    """Vouches for the deployment session token (``THOR_DASHBOARD_SESSION_TOKEN``).

    ``supports_session`` is True — the presented bearer/``?token=`` IS the session
    credential the middleware seam verifies — while ``interactive_login`` is False: there
    is no browser sign-in flow, so login surfaces must not offer it.
    """

    name = "session-token"
    display_name = "Deployment Session Token"
    supports_password = False
    supports_session = True
    interactive_login = False
    _NOT_INTERACTIVE = (
        "SessionTokenProvider has no login flow: clients present the provisioned session "
        "token directly (Authorization: Bearer, or ?token= on the /api/ws upgrade).")
    _NO_START_LOGIN = _NOT_INTERACTIVE

    def __init__(self, *, token: str, one_use: bool = False, state_path: Path | None = None) -> None:
        if not token:
            raise ValueError("token must be non-empty")
        self._token = token
        self._one_use = bool(one_use)
        self._state_path = state_path
        self._lock = threading.Lock()

    # ---- one-use bootstrap exchange + derived sessions -------------------
    # The exchange burns the provisioned token for exchange purposes: the
    # same token presented again is refused, across restarts (state file
    # holds only its hash). The cookie session is a separate HMAC-derived
    # credential, never the deployment token itself. With one_use enabled
    # the standing bearer/header legs also stop working after the exchange;
    # by default they keep working (Desktop multi-device/reconnect), which
    # is a documented mitigation boundary, not a full burn.

    def _path(self) -> Path:
        if self._state_path is None:
            from thor_constants import get_thor_home
            self._state_path = get_thor_home() / "dashboard_auth" / "session-token-state.json"
        return self._state_path

    def _load_state(self) -> dict:
        try:
            data = json.loads(self._path().read_text(encoding="utf-8-sig"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_state(self, state: dict) -> None:
        # Own atomic write: plugins must not import core utils (boundary lint).
        import tempfile
        path = self._path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".session-token-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(state))
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _token_hash(self) -> str:
        return hashlib.sha256(self._token.encode("utf-8")).hexdigest()

    def _mint(self, sid: str, kind: str, ttl: int) -> tuple[str, int]:
        exp = int(time.time()) + ttl
        payload = base64.urlsafe_b64encode(
            json.dumps({"sid": sid, "exp": exp, "kind": kind, "jti": secrets.token_urlsafe(8)}, separators=(",", ":")).encode()
        ).decode().rstrip("=")
        sig = hmac.new(self._token.encode(), f"thor-dashboard-{kind}-v1.{payload}".encode(),
                       hashlib.sha256).hexdigest()
        return f"thor-session.{payload}.{sig}", exp

    def _parse_derived(self, presented: str, kind: str) -> dict | None:
        try:
            prefix, payload, sig = (presented or "").split(".", 2)
            if prefix != "thor-session":
                return None
            expected = hmac.new(self._token.encode(), f"thor-dashboard-{kind}-v1.{payload}".encode(),
                                hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig, expected):
                return None
            data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
            if not isinstance(data, dict) or data.get("kind") != kind:
                return None
            if int(data.get("exp", 0)) <= int(time.time()):
                return None
            if str(data.get("sid", "")) in (self._load_state().get("revoked_sids") or []):
                return None
            return data
        except (ValueError, TypeError):
            return None

    def _derived_session(self, sid: str) -> Session:
        access, exp = self._mint(sid, "access", _SESSION_HORIZON_SECONDS)
        refresh, _ = self._mint(sid, "refresh", 30 * 24 * 60 * 60)
        return Session(user_id="deployment-token", email="", display_name="Deployment session token",
                       org_id="", provider=self.name, expires_at=exp,
                       access_token=access, refresh_token=refresh)

    def consume_bootstrap(self, presented: str) -> Optional[Session]:
        """Trade the provisioned token for a derived session, exactly once.

        A wrong token burns nothing. The consumed hash persists (0600), so a
        restart does not revive the exchange; rotating the token (new hash)
        allows one exchange again.
        """
        if not self.matches_token(presented or ""):
            return None
        with self._lock:
            state = self._load_state()
            if state.get("consumed_hash") == self._token_hash():
                return None
            state["consumed_hash"] = self._token_hash()
            try:
                self._save_state(state)
            except OSError:
                logger.warning("%s: could not persist one-use exchange state; refusing exchange", _TAG)
                return None
        return self._derived_session(secrets.token_urlsafe(16))

    # ---- session verification ---------------------------------------------

    def matches_token(self, token: str) -> bool:
        """Whether *token* is the credential this provider read at startup (constant time)."""
        return bool(token) and hmac.compare_digest(token.encode("utf-8"), self._token.encode("utf-8"))

    def verify_session(self, *, access_token: str) -> Optional[Session]:
        derived = self._parse_derived(access_token or "", "access")
        if derived is not None:
            return Session(user_id="deployment-token", email="", display_name="Deployment session token",
                           org_id="", provider=self.name, expires_at=int(derived["exp"]),
                           access_token=access_token, refresh_token="")
        if not self.matches_token(access_token):
            return None
        if self._one_use and self._load_state().get("consumed_hash") == self._token_hash():
            return None
        return Session(
            user_id="deployment-token", email="", display_name="Deployment session token",
            org_id="", provider=self.name,
            expires_at=int(time.time()) + _SESSION_HORIZON_SECONDS,
            access_token=access_token, refresh_token="")

    def refresh_session(self, *, refresh_token: str) -> Session:
        derived = self._parse_derived(refresh_token or "", "refresh")
        if derived is None:
            raise RefreshExpiredError("the deployment session token has no refresh token")
        return self._derived_session(str(derived["sid"]))

    def revoke_session(self, *, refresh_token: str) -> None:
        derived = self._parse_derived(refresh_token or "", "refresh")
        if derived is None:
            return
        with self._lock:
            state = self._load_state()
            revoked = list(state.get("revoked_sids") or [])
            if str(derived["sid"]) not in revoked:
                revoked.append(str(derived["sid"]))
                state["revoked_sids"] = revoked[-256:]
                try:
                    self._save_state(state)
                except OSError:
                    logger.warning("%s: could not persist session revocation", _TAG)


# ---- Plugin entry point ----

def register(ctx) -> None:
    """Register ``SessionTokenProvider`` when the deployment session token is provisioned
    and not disabled; a no-op otherwise (so the gate's fail-closed message keeps steering
    interactive deployments toward basic-auth / OAuth)."""
    global LAST_SKIP_REASON
    LAST_SKIP_REASON = ""
    kwargs, LAST_SKIP_REASON = register_provider(ctx, logger, _TAG, SessionTokenProvider, _settings)
    if kwargs is not None:
        logger.info(
            "%s: registered deployment session-token provider — the provisioned "
            "THOR_DASHBOARD_SESSION_TOKEN authorizes the gated dashboard "
            "(bearer REST + /api/ws ?token=).", _TAG)
