"""A failed config load hands ``_parse_compression_config`` ``{}``; every key must fall back to
DEFAULT_CONFIG, and an explicit ``threshold_tokens: null`` must stay the ratio-only opt-out."""

from types import SimpleNamespace

import pytest

from agent.agent_init import _compression_threshold, _parse_compression_config
from agent.conversation_compression_deadline import (
    DEFAULT_CONTEXT_TIMEOUT_SECONDS,
    DEFAULT_CONTEXT_TOTAL_CEILING_SECONDS,
    resolve_context_compression_hard_ceiling,
)
from thor_cli.config import DEFAULT_CONFIG, _validate_config_key


def _agent():
    return SimpleNamespace(model="m", provider="openrouter", api_mode="chat_completions", quiet_mode=True)


@pytest.mark.parametrize(
    ("agent_cfg", "expected"),
    [
        ({}, DEFAULT_CONFIG["compression"]["threshold_tokens"]),  # config-load failure → shipped default
        ({"compression": {"threshold_tokens": None}}, None),  # explicit null → ratio-only opt-out
    ],
)
def test_threshold_tokens_default_and_null_opt_out(agent_cfg, expected):
    cs = _parse_compression_config(_agent(), agent_cfg)
    assert cs.threshold_tokens == expected
    assert cs.threshold == DEFAULT_CONFIG["compression"]["threshold"]


def test_context_hard_ceiling_is_registered_and_resolves():
    """``compression.context_hard_ceiling_seconds`` is read at runtime, so it must be a
    registered default (``thor config set`` accepts it without an unknown-key notice)
    whose shipped value keeps the opt-in outer limit off."""
    assert DEFAULT_CONFIG["compression"]["context_hard_ceiling_seconds"] == 0
    assert _validate_config_key("compression.context_hard_ceiling_seconds") == (True, None)
    # The shipped default resolves to off, exactly like an absent key.
    assert resolve_context_compression_hard_ceiling(DEFAULT_CONFIG["compression"]) == 0.0
    assert resolve_context_compression_hard_ceiling({}) == 0.0


@pytest.mark.parametrize(
    ("cfg", "expected"),
    [
        ({"context_hard_ceiling_seconds": 300}, 300.0),
        ({"context_hard_ceiling_seconds": "45"}, 45.0),
        ({"context_hard_ceiling_seconds": 0}, 0.0),
        ({"context_hard_ceiling_seconds": -5}, 0.0),
        ({"context_hard_ceiling_seconds": True}, 0.0),  # bool is not a duration
        ({"context_hard_ceiling_seconds": "soon"}, 0.0),
        ({"context_hard_ceiling_seconds": float("inf")}, 0.0),
        ({"context_hard_ceiling_seconds": float("nan")}, 0.0),
        ({"context_hard_ceiling_seconds": None}, 0.0),
    ],
)
def test_context_hard_ceiling_resolver_values(cfg, expected):
    assert resolve_context_compression_hard_ceiling(cfg) == expected


def _hygiene_seeded_defaults():
    """The hygiene knobs' fallback values are seeded where ``_HygieneSettings``
    is constructed; read those literals so drift from DEFAULT_CONFIG fails."""
    import ast
    from pathlib import Path

    tree = ast.parse(Path("gateway/run_turn_hygiene.py").read_text(encoding="utf-8"))
    seeded = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "_HygieneSettings":
            seeded = {kw.arg: ast.literal_eval(kw.value) for kw in node.keywords if kw.arg}
    return {
        "hygiene_hard_message_limit": seeded["hard_msg_limit"],
        "hygiene_timeout_seconds": seeded["timeout_seconds"],
        "hygiene_total_ceiling_seconds": seeded["total_ceiling_seconds"],
        "hygiene_failure_cooldown_seconds": seeded["failure_cooldown_seconds"],
        "hygiene_max_turn_hold_seconds": seeded["max_turn_hold_seconds"],
    }


def test_every_compression_key_fallback_matches_default_config(monkeypatch):
    """Table: every ``DEFAULT_CONFIG["compression"]`` key, resolved from an empty
    config by whichever parser/resolver owns it, must equal the shipped default.
    A new key without a table row (or a fallback that drifts) fails here."""
    cs = _parse_compression_config(_agent(), {})
    # codex_gpt55_autoraise has no settings field: its fallback is observable as
    # the 85% raise for a Codex-route gpt-5.5 when the key is absent.
    codex_agent = SimpleNamespace(model="gpt-5.5", provider="openai-codex")
    autoraise_fallback = _compression_threshold(codex_agent, {})[0] == 0.85
    assert _compression_threshold(codex_agent, {"codex_gpt55_autoraise": False})[0] == 0.50

    import gateway.run as gateway_run

    monkeypatch.setattr(gateway_run, "_load_gateway_config", dict)
    progress_notices_fallback = gateway_run._gateway_compression_progress_notices_enabled()

    fallback = {
        # _parse_compression_config fields (renamed where the parser renames them)
        "enabled": cs.enabled,
        "checkpoint_required": cs.checkpoint_required,
        "threshold": cs.threshold,
        "threshold_tokens": cs.threshold_tokens,
        "target_ratio": cs.target_ratio,
        "tail_mode": cs.tail_mode,
        "protect_last_n": cs.protect_last,
        "min_tail_user_messages": cs.min_tail_users,
        "max_attempts": cs.max_attempts,
        "proactive_prune_tokens": cs.proactive_prune_tokens,
        "proactive_prune_min_result_chars": cs.proactive_prune_min_chars,
        "proactive_prune_min_reclaim_tokens": cs.proactive_prune_min_reclaim,
        "micro_compact": cs.micro_compact,
        "micro_compact_every_n_turns": cs.micro_compact_every_n_turns,
        "micro_compact_defrag_threshold_tokens": cs.micro_compact_defrag_tokens,
        "protect_first_n": cs.protect_first,
        "abort_on_summary_failure": cs.abort_on_summary_failure,
        "codex_gpt55_autoraise_notice": cs.autoraise_notice_enabled,
        "codex_app_server_auto": cs.codex_app_server_auto,
        "codex_responses_native": cs.codex_responses_native,
        "codex_responses_compact_threshold": cs.codex_responses_compact_threshold,
        "in_place": cs.in_place,
        "model_thresholds": cs.model_thresholds,
        "idle_compact_after_seconds": cs.idle_compact_after_seconds,
        "prepare_ahead": cs.prepare_ahead,
        # threshold helper / gateway readers / deadline resolvers
        "codex_gpt55_autoraise": autoraise_fallback,
        "progress_notices": progress_notices_fallback,
        "context_timeout_seconds": DEFAULT_CONTEXT_TIMEOUT_SECONDS,
        "context_total_ceiling_seconds": DEFAULT_CONTEXT_TOTAL_CEILING_SECONDS,
        "context_hard_ceiling_seconds": resolve_context_compression_hard_ceiling({}),
        **_hygiene_seeded_defaults(),
    }
    defaults = DEFAULT_CONFIG["compression"]
    assert set(fallback) == set(defaults), (
        f"table/default key drift: only in table {sorted(set(fallback) - set(defaults))}, "
        f"only in DEFAULT_CONFIG {sorted(set(defaults) - set(fallback))}"
    )
    for key, expected in defaults.items():
        assert fallback[key] == expected, f"{key}: fallback {fallback[key]!r} != default {expected!r}"


def test_hygiene_reader_maps_every_hygiene_key():
    """The gateway hygiene reader must accept each hygiene key at its shipped
    default and keep the seeded fallback when the section is absent."""
    from gateway.run_turn_hygiene import GatewayTurnHygieneMixin

    defaults = DEFAULT_CONFIG["compression"]
    hs = SimpleNamespace(
        model="m", config_context_length=None, provider=None, base_url=None,
        compression_enabled=True, hard_msg_limit=1, timeout_seconds=1.0,
        total_ceiling_seconds=1.0, max_turn_hold_seconds=1.0, failure_cooldown_seconds=1.0,
    )
    GatewayTurnHygieneMixin._hmwa_hygiene_read_config(hs, {"compression": dict(defaults)})
    assert hs.hard_msg_limit == defaults["hygiene_hard_message_limit"]
    assert hs.timeout_seconds == defaults["hygiene_timeout_seconds"]
    assert hs.total_ceiling_seconds == defaults["hygiene_total_ceiling_seconds"]
    assert hs.max_turn_hold_seconds == defaults["hygiene_max_turn_hold_seconds"]
    assert hs.failure_cooldown_seconds == defaults["hygiene_failure_cooldown_seconds"]

    seeded = _hygiene_seeded_defaults()
    hs2 = SimpleNamespace(
        model="m", config_context_length=None, provider=None, base_url=None,
        compression_enabled=True,
        hard_msg_limit=seeded["hygiene_hard_message_limit"],
        timeout_seconds=seeded["hygiene_timeout_seconds"],
        total_ceiling_seconds=seeded["hygiene_total_ceiling_seconds"],
        max_turn_hold_seconds=seeded["hygiene_max_turn_hold_seconds"],
        failure_cooldown_seconds=seeded["hygiene_failure_cooldown_seconds"],
    )
    GatewayTurnHygieneMixin._hmwa_hygiene_read_config(hs2, {})
    assert hs2.hard_msg_limit == seeded["hygiene_hard_message_limit"]
    assert hs2.timeout_seconds == seeded["hygiene_timeout_seconds"]
    assert hs2.total_ceiling_seconds == seeded["hygiene_total_ceiling_seconds"]
