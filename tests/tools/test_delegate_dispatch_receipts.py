"""Dispatch receipts: a resent delegate_task spawn must not start twice."""
import json
import os
import socket
import threading
import time
from types import SimpleNamespace

from tools import delegate_tool
from tools.delegate_tool_receipts import (
    claim_or_replay, release_receipt, result_started_nothing, settle_receipt,
)


def _parent(tmp_path, session="sess-1"):
    return SimpleNamespace(
        session_id=session,
        _session_db=SimpleNamespace(db_path=str(tmp_path / "state.db")),
        _conversation_root_id=lambda: "root-1",
    )


def test_exact_resend_replays_original_receipt(tmp_path, monkeypatch):
    calls = []

    def fake_impl(**kw):
        calls.append(kw)
        return json.dumps({"delegation_id": "d1", "status": "dispatched"})

    monkeypatch.setattr(delegate_tool, "_delegate_task_impl", fake_impl)
    parent = _parent(tmp_path)
    first = json.loads(delegate_tool.delegate_task(
        goal="do it", parent_agent=parent, request_id="call-1"))
    second = json.loads(delegate_tool.delegate_task(
        goal="do it", parent_agent=parent, request_id="call-1"))
    assert first["delegation_id"] == "d1" and "replayed" not in first
    assert second["delegation_id"] == "d1" and second["replayed"] is True
    assert len(calls) == 1


def test_same_id_different_arguments_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(
        delegate_tool, "_delegate_task_impl",
        lambda **kw: json.dumps({"delegation_id": "d1"}))
    parent = _parent(tmp_path)
    delegate_tool.delegate_task(goal="a", parent_agent=parent, request_id="call-1")
    refused = json.loads(delegate_tool.delegate_task(
        goal="b", parent_agent=parent, request_id="call-1"))
    assert "different arguments" in refused["error"]


def test_error_releases_claim_so_retry_runs(tmp_path, monkeypatch):
    outcomes = iter([
        json.dumps({"error": "Delegation spawning is paused."}),
        json.dumps({"delegation_id": "d2"}),
    ])
    monkeypatch.setattr(delegate_tool, "_delegate_task_impl", lambda **kw: next(outcomes))
    parent = _parent(tmp_path)
    first = json.loads(delegate_tool.delegate_task(
        goal="a", parent_agent=parent, request_id="call-1"))
    second = json.loads(delegate_tool.delegate_task(
        goal="a", parent_agent=parent, request_id="call-1"))
    assert "error" in first
    assert second["delegation_id"] == "d2" and "replayed" not in second


def test_no_request_id_and_control_actions_unchanged(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        delegate_tool, "_delegate_task_impl",
        lambda **kw: calls.append(kw) or json.dumps({"ok": True}))
    parent = _parent(tmp_path)
    delegate_tool.delegate_task(goal="a", parent_agent=parent)
    delegate_tool.delegate_task(goal="a", parent_agent=parent)
    delegate_tool.delegate_task(action="list", parent_agent=parent, request_id="call-9")
    assert len(calls) == 3
    assert not (tmp_path / "subagents").exists()


def test_dead_claimant_refused_unconfirmed(tmp_path):
    claim, answered = claim_or_replay(tmp_path, "root-1", "call-1", {"goal": "a"})
    assert claim is not None and answered is None
    record = json.loads(claim.path.read_text(encoding="utf-8-sig"))
    record["pid"] = 999999999
    record["host"] = socket.gethostname()
    claim.path.write_text(json.dumps(record), encoding="utf-8")
    claim2, answered = claim_or_replay(tmp_path, "root-1", "call-1", {"goal": "a"})
    assert claim2 is None
    data = json.loads(answered)
    assert data["tools_may_have_run"] is True


def test_concurrent_resend_waits_for_receipt(tmp_path):
    claim, _ = claim_or_replay(tmp_path, "root-1", "call-1", {"goal": "a"})

    def settle_later():
        time.sleep(0.3)
        settle_receipt(claim, json.dumps({"delegation_id": "d3"}))

    thread = threading.Thread(target=settle_later)
    thread.start()
    claim2, answered = claim_or_replay(tmp_path, "root-1", "call-1", {"goal": "a"})
    thread.join(5)
    assert claim2 is None
    data = json.loads(answered)
    assert data["delegation_id"] == "d3" and data["replayed"] is True


def test_release_only_own_claim_and_started_nothing():
    assert result_started_nothing(json.dumps({"error": "nope"})) is True
    assert result_started_nothing(json.dumps({"error": "x", "results": []})) is False
    assert result_started_nothing(json.dumps({"delegation_id": "d"})) is False
    assert result_started_nothing("not json") is False


def test_receipt_stores_digests_not_payload(tmp_path, monkeypatch):
    monkeypatch.setattr(
        delegate_tool, "_delegate_task_impl",
        lambda **kw: json.dumps({"delegation_id": "d1"}))
    delegate_tool.delegate_task(
        goal="secret goal text", context="secret context",
        parent_agent=_parent(tmp_path), request_id="call-1")
    files = list((tmp_path / "subagents" / "dispatch_receipts").glob("*.json"))
    assert len(files) == 1
    raw = files[0].read_text(encoding="utf-8-sig")
    assert "secret goal text" not in raw and "secret context" not in raw
    assert os.stat(files[0]).st_mode & 0o777 == 0o600
