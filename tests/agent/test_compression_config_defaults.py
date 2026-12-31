"""A failed config load hands ``_parse_compression_config`` ``{}``; every key must fall back to
DEFAULT_CONFIG, and an explicit ``threshold_tokens: null`` must stay the ratio-only opt-out."""

from types import SimpleNamespace

import pytest

from agent.agent_init import _parse_compression_config
from agent.conversation_compression_deadline import resolve_context_compression_hard_ceiling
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
