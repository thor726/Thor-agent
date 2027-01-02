"""The approval entry carries an absolute ``expires_at`` deadline for clients.

The desktop retires its card at that deadline even when the backend's
``request.cancel`` never arrives, so the stamp must ride the notify payload and
the ``approval.pending`` snapshot (both copy ``entry.data``), must be measured
from when the entry is queued with the captured ``timeout_s``, and must not
change the wait itself: a timeout stays unresolved and a resolve after expiry
finds nothing pending.
"""

import time

from tools import approval as mod
from tools import approval_gateway_wait as wait_mod

SESSION_KEY = "approval-expiry"
APPROVAL = {"command": "rm -rf build", "description": "d", "pattern_key": "dangerous", "pattern_keys": ["dangerous"]}


def _clear():
    mod._gateway_queues.clear()
    mod._gateway_notify_cbs.clear()


def test_entry_carries_expires_at_from_enqueue_plus_captured_timeout(monkeypatch):
    _clear()
    monkeypatch.setattr(wait_mod._ctx, "_fire_approval_hook", lambda name, **kw: None)
    monkeypatch.setattr(wait_mod._ctx, "_get_approval_timeout", lambda: 120)
    seen = {}

    def notify(data):
        seen["payload"] = dict(data)
        seen["pending"] = mod.list_gateway_approvals(SESSION_KEY)
        seen["oldest"] = mod.get_pending_gateway_approval(SESSION_KEY)
        # Answer at once so the wait returns without polling.
        assert mod.resolve_gateway_approval(SESSION_KEY, "once", request_id=data["request_id"]) == 1

    before = time.time()
    decision = wait_mod._await_gateway_decision(SESSION_KEY, notify, APPROVAL)
    after = time.time()

    assert decision == {"resolved": True, "choice": "once", "reason": None}
    for snapshot in (seen["payload"], seen["pending"][0], seen["oldest"]):
        assert snapshot["timeout_s"] == 120
        assert before + 120 <= snapshot["expires_at"] <= after + 120


def test_timeout_stays_unresolved_and_late_resolve_finds_nothing(monkeypatch):
    _clear()
    monkeypatch.setattr(wait_mod._ctx, "_fire_approval_hook", lambda name, **kw: None)
    monkeypatch.setattr(wait_mod._ctx, "_get_approval_timeout", lambda: 0)
    payloads = []

    decision = wait_mod._await_gateway_decision(SESSION_KEY, payloads.append, APPROVAL)

    assert decision == {"resolved": False, "choice": None, "reason": None}
    # A zero window stamps a deadline already reached, never a future one.
    assert payloads[0]["expires_at"] <= time.time()
    assert mod.resolve_gateway_approval(SESSION_KEY, "once", request_id=payloads[0]["request_id"]) == 0
    assert mod.list_gateway_approvals(SESSION_KEY) == []
