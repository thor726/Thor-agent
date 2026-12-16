"""Item 7 (Fase 1 sync): ``gateway.approval_actor.approval_is_list_only``.

Ported from upstream v1.0.0 ``gateway/approval_actor.py``: reads the ``approvers_only`` flag
pinned to the pending approval (via Thor's ``tools.approval.list_gateway_approval_authority``),
so adapters can refuse silently in peer-bot rooms.
"""

import gateway.approval_actor as approval_actor_mod
import tools.approval as approval_mod
from gateway.approval_actor import approval_is_list_only


def test_true_only_for_the_matching_list_only_request(monkeypatch):
    monkeypatch.setattr(approval_mod, "list_gateway_approval_authority", lambda key: [
        {"request_id": "r1", "approvers_only": True},
        {"request_id": "r2", "approvers_only": False},
    ])
    assert approval_is_list_only("s", "r1") is True
    assert approval_is_list_only("s", "r2") is False
    assert approval_is_list_only("s", "r3") is False


def test_false_without_a_request_id_or_without_pending(monkeypatch):
    monkeypatch.setattr(approval_mod, "list_gateway_approval_authority", lambda key: [
        {"request_id": "r1", "approvers_only": True},
    ])
    assert approval_is_list_only("s", None) is False
    assert approval_is_list_only("s", "") is False
    monkeypatch.setattr(approval_mod, "list_gateway_approval_authority", lambda key: [])
    assert approval_is_list_only("s", "r1") is False
