"""Redaction-safe forensic logging at the flat-OAuth quarantine path.

When a flat OAuth provider's bootstrap session takes a terminal
``invalid_grant`` its dead tokens are quarantined (cleared from the stored
state) by ``_quarantine_flat_oauth_state``. Historically this was completely
silent for the Nous provider — no WARNING+ record at the terminal rejection,
only a downstream "No access token found" warning once the pool was already
empty. These tests lock in the redaction half of that contract for the
generic quarantine path: the raw refresh token (and the access token and
agent key) must never appear in log output, and the dead token material
must actually be stripped from the state with a ``last_auth_error`` marker
left behind.
"""

import hashlib
import logging

from thor_cli.auth import AuthError, _quarantine_flat_oauth_state


# A distinctive, obviously-fake refresh token so the redaction assertion is
# unambiguous if it ever leaks.
_FAKE_RT = "rt_LEAK_CANARY_do_not_log_raw_0123456789abcdef"
_EXPECTED_FP = hashlib.sha256(_FAKE_RT.encode("utf-8")).hexdigest()[:12]


def _make_state(**overrides):
    state = {
        "portal_base_url": "https://portal.example.com",
        "client_id": "test-client-id",
        "access_token": "at_SECRET_access_token_material",
        "refresh_token": _FAKE_RT,
        "agent_key": "agent_key_SECRET_material",
        "agent_key_id": "ak-12345",
        "expires_at": "2020-01-01T00:00:00+00:00",  # in the past
        "obtained_at": "2019-12-31T00:00:00+00:00",
    }
    state.update(overrides)
    return state


def _error():
    return AuthError(
        "invalid_grant: token expired or revoked",
        provider="minimax-oauth",
        code="invalid_grant",
        relogin_required=True,
    )


def test_raw_refresh_token_never_logged(caplog):
    """Load-bearing redaction-safety test: the raw secret must never appear."""
    state = _make_state()
    with caplog.at_level(logging.DEBUG, logger="thor_cli.auth"):
        _quarantine_flat_oauth_state(state, "minimax-oauth", _error())

    text = caplog.text
    assert _FAKE_RT not in text, "RAW refresh token leaked into log output!"
    # Belt-and-suspenders: the access token and agent key must not leak either.
    assert "at_SECRET_access_token_material" not in text
    assert "agent_key_SECRET_material" not in text


def test_quarantine_strips_dead_tokens_and_marks_last_error():
    """Quarantine clears the dead token material and records why."""
    state = _make_state()
    _quarantine_flat_oauth_state(state, "minimax-oauth", _error())

    for key in ("access_token", "refresh_token", "expires_at", "obtained_at"):
        assert key not in state, f"{key} was not stripped by quarantine"
    marker = state["last_auth_error"]
    assert marker["provider"] == "minimax-oauth"
    assert marker["reason"] == "runtime_refresh_failure"
    assert marker["relogin_required"] is True
