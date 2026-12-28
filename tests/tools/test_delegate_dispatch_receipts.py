"""Dispatch receipts: a resent delegate_task spawn must not start twice."""
import json
import os
import socket
import threading
import time
from types import SimpleNamespace

from tools import delegate_tool
from tools.delegate_tool_receipts import (
    claim_or_replay, held_request_ids, release_receipt, result_started_nothing,
    settle_receipt,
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


# --- held-id uniquify: a fresh emission after compression must run ---------

def _call(call_id, name="delegate_task", arguments='{"goal": "fresh"}'):
    return SimpleNamespace(
        id=call_id, type="function",
        function=SimpleNamespace(name=name, arguments=arguments))


def _emitting_agent(tmp_path, session="sess-1"):
    """Agent double for validate_tool_calls: real uniquify, receipt home in tmp."""
    from agent.message_sanitization import uniquify_tool_call_ids
    return SimpleNamespace(
        session_id=session,
        _session_db=SimpleNamespace(db_path=str(tmp_path / "state.db")),
        valid_tool_names={"delegate_task", "read_file"},
        log_prefix="",
        _invalid_tool_retries=0, _invalid_json_retries=0,
        _uniquify_tool_call_ids=staticmethod(uniquify_tool_call_ids),
        _repair_tool_call=lambda name: None,
        _vprint=lambda *a, **k: None,
        _buffer_vprint=lambda *a, **k: None,
    )


def _emit(agent, tool_calls, messages=()):
    """Fresh emission: validate with the given visible history (empty after
    compression dropped the original call)."""
    from agent.turn_tool_validation import validate_tool_calls
    verdict = validate_tool_calls(
        agent, SimpleNamespace(content="", tool_calls=tool_calls), "tool_calls",
        messages=list(messages), conversation_history=[], api_call_count=1,
        effective_task_id="t1")
    assert verdict.action == "ok"
    return tool_calls


def test_held_ids_only_for_delegate_calls_of_same_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(
        delegate_tool, "_delegate_task_impl",
        lambda **kw: json.dumps({"delegation_id": "d1"}))
    parent = _parent(tmp_path)
    delegate_tool.delegate_task(goal="a", parent_agent=parent, request_id="call_0")
    agent = _emitting_agent(tmp_path)
    assert held_request_ids(agent, [_call("call_0")]) == {"call_0"}
    assert held_request_ids(agent, [_call("call_0", name="read_file")]) == set()
    assert held_request_ids(agent, [_call("call_9")]) == set()
    other = _emitting_agent(tmp_path, session="sess-2")
    assert held_request_ids(other, [_call("call_0")]) == set()
    # A still-claimed (unsettled) receipt is held too.
    claim, _ = claim_or_replay(tmp_path, "sess-1", "call_1", {"goal": "x"})
    assert claim is not None
    assert held_request_ids(agent, [_call("call_1")]) == {"call_1"}


def test_fresh_call_after_compression_runs_instead_of_replaying(tmp_path, monkeypatch):
    calls = []

    def fake_impl(**kw):
        calls.append(kw)
        return json.dumps({"delegation_id": f"d{len(calls)}", "status": "dispatched"})

    monkeypatch.setattr(delegate_tool, "_delegate_task_impl", fake_impl)
    parent = _parent(tmp_path)
    first = json.loads(delegate_tool.delegate_task(
        goal="old goal", parent_agent=parent, request_id="call_0"))
    assert first["delegation_id"] == "d1"

    # Compression dropped the original call: the provider reuses call_0 for a
    # fresh, different spawn. Emission renames it away from the held receipt
    # and the new spawn runs.
    agent = _emitting_agent(tmp_path)
    fresh = _emit(agent, [_call("call_0", arguments='{"goal": "new goal"}')])[0]
    assert fresh.id == "call_0_d2"
    second = json.loads(delegate_tool.delegate_task(
        goal="new goal", parent_agent=parent, request_id=fresh.id))
    assert second["delegation_id"] == "d2" and "replayed" not in second
    assert len(calls) == 2

    # The guarantees under the held id itself are unchanged: an exact resend
    # replays the original receipt, different arguments are refused.
    replay = json.loads(delegate_tool.delegate_task(
        goal="old goal", parent_agent=parent, request_id="call_0"))
    assert replay["delegation_id"] == "d1" and replay["replayed"] is True
    refused = json.loads(delegate_tool.delegate_task(
        goal="other goal", parent_agent=parent, request_id="call_0"))
    assert "different arguments" in refused["error"]
    assert len(calls) == 2


def test_fresh_identical_call_after_compression_is_not_swallowed(tmp_path, monkeypatch):
    # Same id AND same payload as the settled original, but a fresh emission
    # (original no longer in visible history): it runs as a new spawn rather
    # than replaying the old receipt.
    calls = []
    monkeypatch.setattr(
        delegate_tool, "_delegate_task_impl",
        lambda **kw: calls.append(kw) or json.dumps({"delegation_id": f"d{len(calls)}"}))
    parent = _parent(tmp_path)
    delegate_tool.delegate_task(goal="same", parent_agent=parent, request_id="call_0")
    fresh = _emit(_emitting_agent(tmp_path),
                  [_call("call_0", arguments='{"goal": "same"}')])[0]
    assert fresh.id == "call_0_d2"
    result = json.loads(delegate_tool.delegate_task(
        goal="same", parent_agent=parent, request_id=fresh.id))
    assert result["delegation_id"] == "d2" and "replayed" not in result


def test_normalized_provider_id_colliding_with_held_receipt_is_renamed(tmp_path, monkeypatch):
    import hashlib
    # A parallel chatcmpl-tool- batch normalizes to call_<digest>; if that
    # digest id already holds a receipt, the fresh call is renamed off it.
    digest_id = "call_" + hashlib.sha256(b"chatcmpl-tool-aaa").hexdigest()[:12]
    monkeypatch.setattr(
        delegate_tool, "_delegate_task_impl",
        lambda **kw: json.dumps({"delegation_id": "d1"}))
    delegate_tool.delegate_task(
        goal="a", parent_agent=_parent(tmp_path), request_id=digest_id)
    batch = _emit(_emitting_agent(tmp_path), [
        _call("chatcmpl-tool-aaa"), _call("chatcmpl-tool-bbb")])
    assert batch[0].id == digest_id + "_d2"
    assert batch[1].id.startswith("call_") and batch[1].id != batch[0].id


def test_other_tool_with_held_id_is_not_renamed(tmp_path, monkeypatch):
    monkeypatch.setattr(
        delegate_tool, "_delegate_task_impl",
        lambda **kw: json.dumps({"delegation_id": "d1"}))
    delegate_tool.delegate_task(
        goal="a", parent_agent=_parent(tmp_path), request_id="call_0")
    batch = _emit(_emitting_agent(tmp_path), [
        _call("call_0", name="read_file", arguments='{"path": "x"}')])
    assert batch[0].id == "call_0"
