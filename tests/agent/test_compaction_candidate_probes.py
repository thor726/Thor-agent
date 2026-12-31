"""Candidate-behaviour probes for the compaction matrix (Batch 0).

Each probe drives a real Thor surface (turn preflight / post-tool gate,
overflow recovery, the compressor itself, the session store, the thinking
replay ledger, the prepared pass, the transcript spool) with a synthetic
transcript and asserts the candidate behaviour end to end. A probe that
passes is a permanent regression test: the behaviour already exists. A
probe marked ``xfail(strict=True)`` reproduces a behaviour that is not
there yet; it locks the scope of the follow-up batches and turns into a
hard failure the moment the behaviour lands, so the marker cannot be
forgotten. The summariser is stubbed only at its model boundary
(``call_llm``) with a fixed summary that quotes nothing back, so anything
quoted, duplicated or lost in the result is the host's doing.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import agent.context_compressor as compressor_module
from agent.context_compressor import ContextCompressor, _skill_pruned_marker
from agent.error_classifier import FailoverReason
from agent.model_metadata import estimate_messages_tokens_rough
from agent.prompt_builder import steer_user_row
from agent.turn_overflow import recover_from_overflow
from agent.turn_preflight import (
    PreflightGateVerdict,
    compress_after_tool_results,
    run_preflight_compression,
)
from agent.turn_retry_state import TurnRetryState


# --------------------------------------------------------------------------
# shared fixtures / helpers
# --------------------------------------------------------------------------

def _compressor(**overrides) -> ContextCompressor:
    kwargs = dict(
        model="test/model", quiet_mode=True, protect_first_n=1, protect_last_n=2,
        config_context_length=100_000,
    )
    kwargs.update(overrides)
    comp = ContextCompressor(**kwargs)
    comp.tail_token_budget = 200
    return comp


def _compress(comp: ContextCompressor, messages: list) -> tuple[list, list]:
    """One forced compaction; returns ``(compressed, summary_dispatches)``."""
    dispatches: list = []

    def fake_call_llm(**kwargs):
        dispatches.append(kwargs)
        response = MagicMock()
        response.choices = [MagicMock()]
        response.choices[0].message.content = "## Goal\nOld work summarized."
        response.choices[0].finish_reason = "stop"
        return response

    with patch.object(compressor_module, "call_llm", fake_call_llm):
        compressed = comp.compress([dict(m) for m in messages], force=True)
    return compressed, dispatches


def _texts(messages: list) -> str:
    return "\n".join(str(m.get("content") or "") for m in messages)


def _filler(n: int, start: int = 0) -> list:
    out = []
    for i in range(start, start + n):
        out.append({"role": "user", "content": f"filler ask {i} " + "f " * 2000})
        out.append({"role": "assistant", "content": f"filler ans {i} " + "g " * 2000})
    return out


def _tool_rounds(start: int, stop: int) -> list:
    out = []
    for i in range(start, stop):
        out.append({
            "role": "assistant", "content": f"step {i} " + "w " * 800,
            "tool_calls": [{"id": f"t{i}", "type": "function",
                            "function": {"name": "terminal", "arguments": "{}"}}],
        })
        out.append({"role": "tool", "tool_call_id": f"t{i}", "content": "result " + "r " * 800})
    return out


_SKILL_SCAFFOLD = (
    '[IMPORTANT: The user has invoked the "pdf" skill, indicating they want you to '
    "follow its instructions. The full skill content is loaded below.]\n"
    "# pdf skill\n" + "skillbody " * 500
    + "\nThe user has provided the following instruction alongside the skill "
    "invocation: build the report"
)


def _gate_agent(labels: list, *, cooldown=None, refuse_trigger: bool = False):
    """Minimal agent double for the preflight / post-tool gates.

    ``_compress_context`` records its trigger label and returns a compacted
    list, so a gate that defers, jumps or double-fires is visible in
    ``labels`` and in the verdict's messages.
    """
    compressor = SimpleNamespace(
        threshold_tokens=100_000, context_length=200_000, last_prompt_tokens=120_000,
        awaiting_real_usage_after_compression=False,
        should_compress=lambda tokens: not refuse_trigger and tokens >= 100_000,
        should_compress_info=lambda tokens: (
            (False, "trigger_cap") if refuse_trigger
            else (tokens >= 100_000, None if tokens >= 100_000 else "below_threshold")
        ),
        get_active_compression_failure_cooldown=lambda: cooldown,
    )

    def compress_context(messages, system, **kwargs):
        labels.append(kwargs.get("trigger"))
        return [{"role": "user", "content": "summary"}], system

    return SimpleNamespace(
        context_compressor=compressor, compression_enabled=True, model="m",
        session_id="s1", _compression_feasibility_checked=True, tools=None,
        _emit_status=lambda _msg: None, _safe_print=lambda *_a: None,
        _compress_context=compress_context, _persist_session=lambda *_a: None,
        _flush_status_buffer=lambda: None,
        _warn_context_overflow_blocked=lambda *_a: labels.append("warn"),
        iteration_budget=SimpleNamespace(refund=lambda: None), _api_call_count=1,
    )


_GATE_MESSAGES = [
    {"role": "user", "content": "x" * 1000},
    {"role": "assistant", "content": "y" * 1000},
    {"role": "user", "content": "current ask"},
]


def _preflight(agent, *, pressure: int, provider_overflow: bool, compression_attempts: int = 0):
    verdict = PreflightGateVerdict(
        action="fallthrough", pending_moa_prepared_request=None,
        messages=list(_GATE_MESSAGES), active_system_prompt="sys",
        conversation_history=None, api_call_count=1, compression_attempts=compression_attempts,
        final_response=None, failed=False, _turn_exit_reason=None,
        _compression_timeout_exhausted=False, _preflight_compression_blocked=False,
        _provider_overflow_recovery_pending=provider_overflow,
        _last_preflight_pressure=0,
    )
    return run_preflight_compression(
        agent, verdict, compressor=agent.context_compressor,
        request_pressure_tokens=pressure,
        provider_overflow_preflight=provider_overflow,
        defer_preflight=lambda _tokens: False, moa_prepared_request=None,
        system_message="sys", user_message="current ask",
        max_compression_attempts=3, effective_task_id="task",
    )


def _post_tool(agent):
    return compress_after_tool_results(
        agent, messages=list(_GATE_MESSAGES), system_message="sys",
        user_message="current ask", active_system_prompt="sys",
        conversation_history=None, compression_attempts=0,
        max_compression_attempts=3, effective_task_id="task",
        final_response=None, turn_exit_reason=None, current_turn_user_idx=2,
    )


# --------------------------------------------------------------------------
# admission: post-tool jump / double summary, overflow cooldown vs fit
# --------------------------------------------------------------------------

def test_post_tool_pressure_compacts_inline_exactly_once():
    """A tool round that crosses the threshold compacts inline before the
    next model call: the full history is not sent on while a background
    pass runs, and exactly one summary pass fires."""
    labels: list = []
    verdict = _post_tool(_gate_agent(labels))

    assert labels == ["post_tool"]
    assert verdict.end_turn is False
    assert verdict.messages == [{"role": "user", "content": "summary"}]
    assert verdict.compression_attempts == 1


def test_overflow_cooldown_checks_fit_before_deferring():
    """Provider-proven overflow, cooldown armed, but the rebuilt request
    (120k) fits the window (200k) while sitting over the compaction
    threshold (100k): the turn should send it, not defer."""
    labels: list = []
    agent = _gate_agent(labels, cooldown={"remaining_seconds": 60.0})
    verdict = _preflight(agent, pressure=120_000, provider_overflow=True)

    assert verdict.action == "fallthrough"
    assert not (verdict.result or {}).get("compression_deferred")


def test_overflow_cooldown_defers_when_rebuilt_request_does_not_fit():
    """The fit check is not a blanket admission: over the window, the cooldown
    deferral stands (fail-closed, never resend a proven-oversized request)."""
    labels: list = []
    agent = _gate_agent(labels, cooldown={"remaining_seconds": 60.0})
    verdict = _preflight(agent, pressure=210_000, provider_overflow=True)

    assert verdict.action == "return"
    assert (verdict.result or {}).get("compression_deferred")


def test_overflow_cooldown_fit_counts_the_output_reservation():
    """120k of input against a 200k window does not fit once a 90k output
    reservation rides the same window, so the turn still defers."""
    labels: list = []
    agent = _gate_agent(labels, cooldown={"remaining_seconds": 60.0})
    agent.max_tokens = 90_000
    verdict = _preflight(agent, pressure=120_000, provider_overflow=True)

    assert verdict.action == "return"
    assert (verdict.result or {}).get("compression_deferred")


def test_overflow_attempts_exhausted_sends_a_fitting_request():
    """Recovery passes spent, but the rebuilt request fits the window: send it
    instead of ending compression-exhausted (the gateway auto-reset path)."""
    labels: list = []
    agent = _gate_agent(labels)
    verdict = _preflight(
        agent, pressure=120_000, provider_overflow=True, compression_attempts=3,
    )

    assert verdict.action == "fallthrough"
    assert not (verdict.result or {}).get("compression_exhausted")


# --------------------------------------------------------------------------
# compressor window: protected head, skill restatement, in-flight, steer
# --------------------------------------------------------------------------

def test_protected_head_larger_than_window_is_pruned_to_fit():
    """A protected head that alone exceeds the window is pruned to fit,
    not returned whole."""
    comp = _compressor(config_context_length=4_000, protect_first_n=3)
    messages = [
        {"role": "system", "content": "SYS " + "s " * 6000},
        {"role": "user", "content": "HEADUSER " + "h " * 6000},
        {"role": "assistant", "content": "HEADANS " + "a " * 6000},
        {"role": "user", "content": "HEAD2 " + "b " * 6000},
    ]
    messages += _filler(10)
    messages += [{"role": "user", "content": "latest ask"}] + _tool_rounds(0, 1)

    compressed, dispatches = _compress(comp, messages)

    assert dispatches, "the probe must reach a real summary pass"
    assert estimate_messages_tokens_rough(compressed) <= comp.context_length


def test_skill_marker_survives_two_passes_exactly_once():
    """A ``/skill`` turn summarised away leaves one reload marker, and a
    second compaction over that handoff keeps exactly one."""
    comp = _compressor()
    messages = [{"role": "system", "content": "sys"},
                {"role": "user", "content": "first ask"}]
    messages += _filler(8)
    messages.append({"role": "user", "content": _SKILL_SCAFFOLD})
    messages.append({"role": "assistant", "content": "working " + "w " * 1000})
    messages += _filler(8, 100)
    messages += [{"role": "user", "content": "latest ask"},
                 {"role": "assistant", "content": "done"}]

    once, _ = _compress(comp, messages)
    assert _texts(once).count(_skill_pruned_marker("pdf")) == 1

    twice, _ = _compress(
        comp, once + _filler(12, 200)
        + [{"role": "user", "content": "newest ask"},
           {"role": "assistant", "content": "ok"}],
    )
    assert _texts(twice).count(_skill_pruned_marker("pdf")) == 1


def test_restated_skill_turn_is_recognised_and_marked_once():
    """The skill invocation is the in-flight task in the protected head,
    so compaction restates it past the handoff; the next pass must still
    recognise it as a skill load and leave one marker, not the body."""
    comp = _compressor(protect_first_n=1)
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": _SKILL_SCAFFOLD, "message_uid": "uid-skill-1"},
    ] + _tool_rounds(0, 15)

    once, _ = _compress(comp, messages)
    twice, _ = _compress(comp, once + _tool_rounds(15, 30))

    assert _texts(twice).count(_skill_pruned_marker("pdf")) == 1
    assert _texts(twice).count("skillbody") < 100
    assert _texts(twice).count("build the report") == 1


def test_inflight_task_is_restated_once_and_not_quoted_to_summary():
    """The in-flight task is restated once after the handoff and never quoted into the summary dispatch."""
    task = "UNIQUE_TASK_MARKER build the widget exactly as specified"
    comp = _compressor(protect_first_n=1)
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": task, "message_uid": "uid-task-1"},
    ] + _tool_rounds(0, 15)

    once, _ = _compress(comp, messages)
    twice, dispatches = _compress(comp, once + _tool_rounds(15, 30))

    assert _texts(twice).count("UNIQUE_TASK_MARKER") == 1
    assert json.dumps(dispatches).count("UNIQUE_TASK_MARKER") == 0


def test_restatement_carries_every_steer_correction():
    """Restatement carries every steer correction of the turn, in order."""
    comp = _compressor(protect_first_n=1)
    steer_one = steer_user_row("STEER_ONE use blue not red")
    steer_one["message_uid"] = "uid-steer-1"
    steer_two = steer_user_row("STEER_TWO ship on friday")
    steer_two["message_uid"] = "uid-steer-2"
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "ORIGINAL_TASK build thing",
         "message_uid": "uid-task-0"},
    ]
    messages += _filler(6)
    messages.append(steer_one)
    messages += _filler(6, 50)
    messages.append(steer_two)
    messages += _filler(6, 90)
    messages += _tool_rounds(0, 1)

    compressed, dispatches = _compress(comp, messages)
    text = _texts(compressed)

    assert dispatches, "the probe must reach a real summary pass"
    assert "STEER_ONE use blue not red" in text
    assert "STEER_TWO ship on friday" in text
    assert text.index("STEER_ONE") < text.index("STEER_TWO")


# --------------------------------------------------------------------------
# restored history, large paste, thinking, plugin engine
# --------------------------------------------------------------------------

def test_restored_history_shows_each_user_message_once(tmp_path):
    """Restored/display history shows a restated user message once per
    message uid, not once per compaction generation."""
    from agent.message_metadata import mark_inflight_restatement
    from persistence.sqlite.state.session_db import SessionDB

    db = SessionDB(tmp_path / "state.db")
    try:
        sid = "restore-probe"
        db.create_session(sid, source="test")
        task = "RESTORE_TASK build the thing"
        db.append_messages_batch(sid, [
            {"role": "user", "content": task, "timestamp": 100.0,
             "message_uid": "uid-restore-1"},
            {"role": "assistant", "content": "working", "timestamp": 101.0},
            {"role": "user", "content": "another ask", "timestamp": 102.0,
             "message_uid": "uid-restore-2"},
            {"role": "assistant", "content": "done", "timestamp": 103.0},
        ])
        for generation in (1, 2):
            restated = {"role": "user", "content": task,
                        "message_uid": "uid-restore-1"}
            mark_inflight_restatement(restated)
            db.archive_and_compact(sid, [
                {"role": "user", "content": f"summary {generation}",
                 "timestamp": 150.0 + generation, "_compressed_summary": True},
                restated,
                {"role": "assistant", "content": "still working",
                 "timestamp": 160.0 + generation},
            ])

        _model, resumed = db.get_resume_conversations(sid)
        paged = db.get_messages(sid, include_compacted=True)
        for rows in (resumed, paged):
            hits = [r for r in rows if task in str(r.get("content") or "")]
            assert len(hits) == 1
    finally:
        db.close()


def test_large_paste_that_fits_window_does_not_reset_session():
    """History is small; the paste itself is ~120k tokens against a 200k
    window (over the 100k threshold). Compression cannot shrink it, but
    it fits, so overflow recovery must retry the send, not exhaust."""
    messages = [
        {"role": "user", "content": "earlier ask"},
        {"role": "assistant", "content": "earlier answer"},
        {"role": "user", "content": "PASTE " + "p " * 240_000},
    ]
    labels: list = []

    def compress_context(msgs, system, **kwargs):
        labels.append(kwargs.get("trigger"))
        return msgs, system  # nothing compressible: the paste is the bulk

    agent = SimpleNamespace(
        context_compressor=SimpleNamespace(context_length=200_000,
                                           threshold_tokens=100_000),
        model="m", session_id="s1", base_url="https://api.example.com/v1",
        provider="custom", api_mode="chat_completions", max_tokens=4096,
        tools=None, log_prefix="", _compress_context=compress_context,
        _persist_session=lambda *_a: None, _flush_status_buffer=lambda: None,
        _vprint=lambda *_a, **_k: None, _buffer_vprint=lambda *_a, **_k: None,
        _buffer_diagnostic_status=lambda *_a: None,
    )
    verdict = recover_from_overflow(
        agent, Exception("context length exceeded"),
        SimpleNamespace(reason=FailoverReason.context_overflow), TurnRetryState(),
        status_code=400, error_msg="context length exceeded",
        wrapped_output_cap_budget=None, messages=messages, api_messages=messages,
        system_message="sys", active_system_prompt="sys",
        conversation_history=None, approx_tokens=120_000, compression_attempts=0,
        max_compression_attempts=3, api_call_count=1, effective_task_id="task",
    )

    assert labels == ["overflow"]
    assert verdict.action == "break"  # restart and send the rebuilt request
    assert not (verdict.result or {}).get("compression_exhausted")


def test_provider_measured_overflow_is_not_admitted_on_local_estimate():
    """The server measured this request over the limit; compression could not
    shrink it. The local estimate fitting must not re-send the same shape --
    the exhausted/auto-reset contract is the honest outcome."""
    messages = [
        {"role": "user", "content": "earlier ask"},
        {"role": "assistant", "content": "earlier answer"},
        {"role": "user", "content": "book the dentist"},
    ]
    agent = SimpleNamespace(
        context_compressor=SimpleNamespace(context_length=200_000,
                                           threshold_tokens=100_000),
        model="m", session_id="s1", base_url="https://api.example.com/v1",
        provider="custom", api_mode="chat_completions", max_tokens=4096,
        tools=None, log_prefix="",
        _compress_context=lambda msgs, system, **_k: (msgs, system),
        _persist_session=lambda *_a: None, _flush_status_buffer=lambda: None,
        _vprint=lambda *_a, **_k: None, _buffer_vprint=lambda *_a, **_k: None,
        _buffer_diagnostic_status=lambda *_a: None,
    )
    verdict = recover_from_overflow(
        agent, Exception("prompt is too long"),
        SimpleNamespace(reason=FailoverReason.context_overflow), TurnRetryState(),
        status_code=400,
        error_msg="prompt is too long: 233153 tokens > 200000 maximum",
        wrapped_output_cap_budget=None, messages=messages, api_messages=messages,
        system_message="sys", active_system_prompt="sys",
        conversation_history=None, approx_tokens=233_153, compression_attempts=0,
        max_compression_attempts=3, api_call_count=1, effective_task_id="task",
    )
    assert verdict.action == "return"
    assert (verdict.result or {}).get("compression_exhausted") is True


def test_under_threshold_rejection_is_not_admitted_on_local_estimate():
    """Numberless provider rejection of a request the local model calls
    comfortably sendable (under the compaction threshold, fits the window):
    the local window/estimate model is wrong for this route, compression
    cannot shrink it, so the exhausted/auto-reset contract stands instead
    of re-sending the same shape."""
    messages = [
        {"role": "user", "content": "MKBIG " + "lorem ipsum " * 2000},
    ]
    agent = SimpleNamespace(
        context_compressor=SimpleNamespace(context_length=65_536,
                                           threshold_tokens=32_768),
        model="m", session_id="s1", base_url="https://api.example.com/v1",
        provider="custom", api_mode="chat_completions", max_tokens=4096,
        tools=None, log_prefix="",
        _compress_context=lambda msgs, system, **_k: (msgs, system),
        _persist_session=lambda *_a: None, _flush_status_buffer=lambda: None,
        _vprint=lambda *_a, **_k: None, _buffer_vprint=lambda *_a, **_k: None,
        _buffer_diagnostic_status=lambda *_a: None,
    )
    verdict = recover_from_overflow(
        agent, Exception("context length exceeded"),
        SimpleNamespace(reason=FailoverReason.context_overflow), TurnRetryState(),
        status_code=400,
        error_msg="This model's maximum context length was exceeded. "
                  "Please reduce the length of the messages.",
        wrapped_output_cap_budget=None, messages=messages, api_messages=messages,
        system_message="sys", active_system_prompt="sys",
        conversation_history=None, approx_tokens=6_000, compression_attempts=0,
        max_compression_attempts=3, api_call_count=1, effective_task_id="task",
    )
    assert verdict.action == "return"
    assert (verdict.result or {}).get("compression_exhausted") is True


def test_overflow_cooldown_under_threshold_still_defers():
    """Provider-proven overflow under the compaction threshold: fit on the
    local estimate does not override the provider's rejection, so the
    cooldown deferral stands."""
    labels: list = []
    agent = _gate_agent(labels, cooldown={"remaining_seconds": 60.0})
    verdict = _preflight(agent, pressure=50_000, provider_overflow=True)

    assert verdict.action == "return"
    assert (verdict.result or {}).get("compression_deferred")


def test_overflow_fit_admission_is_one_shot_and_session_bound():
    """The admission overflow recovery grants is consumed by the forced
    preflight re-check: the fitting request is sent without a second summary
    pass, and neither a later request nor another session inherits it."""
    labels: list = []
    agent = _gate_agent(labels)
    agent._admitted_overflow_fit_session_id = "s1"
    verdict = _preflight(agent, pressure=120_000, provider_overflow=True)
    assert verdict.action == "fallthrough"
    assert labels == []  # admitted, not summarised again
    assert agent._admitted_overflow_fit_session_id is None

    # Consumed: the next over-threshold forced preflight compresses as usual.
    verdict = _preflight(agent, pressure=120_000, provider_overflow=True)
    assert verdict.action == "continue"
    assert labels == ["pre_api"]

    # Another session's admission never admits this session's request.
    labels = []
    agent = _gate_agent(labels)
    agent._admitted_overflow_fit_session_id = "other-session"
    verdict = _preflight(agent, pressure=120_000, provider_overflow=True)
    assert verdict.action == "continue"
    assert labels == ["pre_api"]
    assert agent._admitted_overflow_fit_session_id is None


class _ThinkingStore:
    """In-memory stand-in for the session model-config ledger."""

    def __init__(self):
        self.rows: dict = {}

    def get_session_model_config_value(self, sid, key, default):
        return self.rows.get((sid, key), default)

    def patch_session_model_config(self, sid, patch):
        for key, value in patch.items():
            self.rows[(sid, key)] = value


def test_thinking_retirement_merges_across_clients_on_rotation():
    """A second client retired a thinking block on the child session
    while this agent still holds the parent's set; carrying the ledger
    across the compression rotation merges both, losing neither."""
    from agent.anthropic_thinking_replay import (
        _fingerprint,
        carry_rejected_thinking_to_session,
        rejected_thinking_fingerprints,
    )

    store = _ThinkingStore()
    fp_parent = _fingerprint({"type": "thinking", "thinking": "a",
                              "signature": "sig-a"})
    fp_child = _fingerprint({"type": "thinking", "thinking": "b",
                             "signature": "sig-b"})
    store.rows[("child", "_anthropic_rejected_thinking")] = [fp_child]
    agent = SimpleNamespace(
        session_id="child", _session_db=store,
        context_compressor=SimpleNamespace(),
        _anthropic_rejected_thinking=("parent", {fp_parent}),
    )

    carry_rejected_thinking_to_session(agent, "parent")

    assert rejected_thinking_fingerprints(store, "child") == {fp_parent, fp_child}


def test_thinking_retirement_is_recorded_whatever_route_compacts():
    """A signature rejection on a non-signed route records the retirement,
    so a later signed route does not replay the same rejected blocks."""
    from agent.anthropic_thinking_replay import rejected_thinking_fingerprints
    from agent.turn_recovery import _recover_format_errors

    store = _ThinkingStore()
    agent = SimpleNamespace(
        session_id="s9", _session_db=store,
        context_compressor=SimpleNamespace(), model="some-model",
        base_url="https://relay.example.com/anthropic",
        api_mode="anthropic_messages", log_prefix="",
        _vprint=lambda *_a, **_k: None,
    )
    block = {"type": "thinking", "thinking": "a", "signature": "sig-a"}
    api_messages = [{
        "role": "assistant", "content": "hi", "reasoning_details": [block],
        "anthropic_content_blocks": [block, {"type": "text", "text": "hi"}],
    }]

    repaired = _recover_format_errors(
        agent, Exception("bad signature"),
        SimpleNamespace(reason=FailoverReason.thinking_signature),
        TurnRetryState(), api_messages, api_messages,
    )

    assert repaired is True
    assert rejected_thinking_fingerprints(store, "s9")


def test_plugin_engine_trigger_refusal_does_not_kill_the_turn():
    """A plugin engine that declines its trigger cap (``should_compress``
    false with a reason) leaves both gates to send the request as-is:
    no exception, no compression call, no ended turn."""
    labels: list = []
    agent = _gate_agent(labels, refuse_trigger=True)

    verdict = _preflight(agent, pressure=150_000, provider_overflow=False)
    assert verdict.action == "fallthrough"

    post_tool = _post_tool(agent)
    assert post_tool.end_turn is False
    assert post_tool.messages == _GATE_MESSAGES
    assert "post_tool" not in labels and "pre_api" not in labels


# --------------------------------------------------------------------------
# secondary: durable count, background history, per-profile spool
# --------------------------------------------------------------------------

def test_compression_count_survives_a_restart(tmp_path):
    from persistence.sqlite.state.session_db import SessionDB

    db = SessionDB(tmp_path / "state.db")
    try:
        sid = "count-probe"
        db.create_session(sid, source="test")
        comp = _compressor()
        comp.bind_session_state(db, sid)
        messages = [{"role": "system", "content": "sys"},
                    {"role": "user", "content": "first ask"}]
        messages += _filler(10)
        messages += [{"role": "user", "content": "latest ask"},
                     {"role": "assistant", "content": "ok"}]
        _compress(comp, messages)
        assert comp.compression_count == 1

        restarted = _compressor()
        restarted.bind_session_state(db, sid)
        assert restarted.compression_count == 1
    finally:
        db.close()


def test_turn_continues_on_background_prepared_history_without_resummary():
    """A summary prepared in the background splices into the next turn's
    history: newer messages stay verbatim and no second summary is paid."""
    from agent import prepared_compaction as prepared_module
    from agent.prepared_compaction import PreparedCompaction

    class StubCompressor(ContextCompressor):
        def _generate_summary(self, turns, focus_topic=None, memory_context="",
                              bypass_cooldown=False):
            self.calls.append(len(turns))
            body = f"Prepared summary of {len(turns)} turns."
            self._previous_summary = body
            return self._with_summary_prefix(body)

    with patch("agent.context_compressor.get_model_context_length",
               return_value=40_960):
        comp = StubCompressor(model="test/model", protect_first_n=3,
                              protect_last_n=5, quiet_mode=True)
        comp.context_length = 40_960
    comp.threshold_tokens = 20_000
    comp.tail_token_budget = 2_500
    comp.calls = []
    comp._session_id = "S1"
    comp.prepared_compaction = PreparedCompaction()
    comp.last_prompt_tokens = 19_500

    messages = [{"role": "system", "content": "sys"}] + [
        {"role": "user" if i % 2 == 0 else "assistant",
         "content": f"m{i} " + "z" * 1200}
        for i in range(30)
    ]
    agent = SimpleNamespace(context_compressor=comp, compression_enabled=True,
                            api_mode="chat_completions")
    thread = prepared_module.maybe_prepare(agent, messages, origin="tool-batch")
    assert thread is not None
    thread.join(5.0)
    assert len(comp.calls) == 1  # the background pass

    grown = messages + [
        {"role": "user", "content": "NEW_TURN_ASK " + "n" * 500},
        {"role": "assistant", "content": "working"},
    ]
    compressed = comp.compress(grown, current_tokens=21_000)

    assert len(comp.calls) == 1  # spliced, not summarised again
    assert "Prepared summary" in _texts(compressed)
    assert "NEW_TURN_ASK" in _texts(compressed)


def test_transcript_spool_is_separated_per_profile(tmp_path):
    """The dropped-transcript spool lives under the active profile home,
    so two profiles sharing one gateway never mix spooled rows."""
    from gateway.shutdown_flush import spool_dropped_transcript_message
    from thor_constants import reset_thor_home_override, set_thor_home_override

    paths = []
    for name in ("profile-a", "profile-b"):
        home = tmp_path / name
        home.mkdir()
        token = set_thor_home_override(home)
        try:
            paths.append(spool_dropped_transcript_message(
                "sess-x", {"role": "user", "content": name}))
        finally:
            reset_thor_home_override(token)

    assert paths[0] is not None and paths[1] is not None
    assert paths[0].parent == tmp_path / "profile-a" / "pending_messages"
    assert paths[1].parent == tmp_path / "profile-b" / "pending_messages"


def test_thinking_retirement_merges_other_client_on_record():
    """Recording a retirement merges fingerprints another client persisted
    for the same session instead of overwriting them with the in-memory set."""
    from agent.anthropic_thinking_replay import (
        _fingerprint, record_rejected_thinking, rejected_thinking_fingerprints,
    )

    store = _ThinkingStore()
    fp_other = _fingerprint({"type": "thinking", "thinking": "b", "signature": "sig-b"})
    store.rows[("s9", "_anthropic_rejected_thinking")] = [fp_other]
    fp_mine = _fingerprint({"type": "thinking", "thinking": "a", "signature": "sig-a"})
    agent = SimpleNamespace(
        session_id="s9", _session_db=store, context_compressor=SimpleNamespace(),
        _anthropic_rejected_thinking=("s9", {fp_mine}),
    )
    block = {"type": "thinking", "thinking": "c", "signature": "sig-c"}
    record_rejected_thinking(agent, [{"role": "assistant", "reasoning_details": [block]}])

    fp_new = _fingerprint(block)
    assert rejected_thinking_fingerprints(store, "s9") == {fp_other, fp_mine, fp_new}


def test_restatement_walks_back_past_interim_reply_to_task_and_steer():
    """A steer delivered after an interim assistant reply still belongs to
    the original task: both are restated once, task first."""
    comp = _compressor(protect_first_n=1)
    steer = steer_user_row("STEER_LATE use green")
    steer["message_uid"] = "uid-steer-late"
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "TASK_ORIGINAL build it", "message_uid": "uid-task-late"},
    ] + _tool_rounds(0, 8) + [
        {"role": "assistant", "content": "Interim reply: halfway there."},
        steer,
    ] + _tool_rounds(8, 16)

    compressed, dispatches = _compress(comp, messages)
    text = _texts(compressed)

    assert text.count("TASK_ORIGINAL build it") == 1
    assert text.count("STEER_LATE use green") == 1
    assert text.index("TASK_ORIGINAL") < text.index("STEER_LATE")
    assert json.dumps(dispatches).count("STEER_LATE") == 0


def test_restatement_presence_is_whole_request_not_substring():
    """A carrier quoting part of the request does not suppress restating
    the whole request; an exact whole restatement is not duplicated."""
    from agent.context_compressor import _INFLIGHT_TASK_REPLAY_HEADER, _SUMMARY_END_MARKER

    comp = _compressor()
    task = "WHOLE_REQUEST build the entire widget carefully"
    carrier = {
        "role": "user", "_compressed_summary": True,
        "content": "summary quoting WHOLE_REQUEST build the entire\n\n"
                   + _SUMMARY_END_MARKER + "\n\nWHOLE_REQUEST build the entire",
    }
    entry = {"kind": "task", "row": {"role": "user", "content": task,
                                     "message_uid": "uid-whole"},
             "text": task, "source": {"role": "user", "content": task,
                                      "message_uid": "uid-whole"}}
    out = comp._reappend_restatements([dict(carrier)], [entry])
    assert _texts(out).count(task) == 1
    assert _INFLIGHT_TASK_REPLAY_HEADER in _texts(out)

    again = comp._reappend_restatements(out, [entry])
    assert _texts(again).count(task) == 1
