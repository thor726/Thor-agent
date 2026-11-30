"""A configured ThorHub relay endpoint wins over the portal-base override.

Regression coverage for the rc.8 catalog E2E finding: a turn whose ``model.base_url``
points at a relay still went to the portal, because the thor pool entry's base was the
portal override rather than the canonical URL. The entry for an env-seeded ThorHub key
carries the raw ``THORHUB_BASE_URL`` as its base (``_seed_from_env``), so the old rule
("only while the entry still carries the canonical URL") never fired for it.
"""

from types import SimpleNamespace

from thor_cli.runtime_provider import _pool_entry_mode_and_url

_CANONICAL = "https://llm.thormarket.site/v1"
_RELAY = "https://relay.example/thor/v1"
_PORTAL = "https://portal.example/thor/v1"


def test_env_seeded_thor_entry_defers_to_configured_relay(monkeypatch):
    """An env-seeded entry's base is the override, not an explicit per-credential endpoint."""
    monkeypatch.setenv("THORHUB_BASE_URL", _PORTAL)
    entry = SimpleNamespace(source="env:THORHUB_API_KEY")
    model_cfg = {"provider": "thor", "base_url": _RELAY}
    _api_mode, base_url = _pool_entry_mode_and_url("thor", entry, model_cfg, "catalog-model-a", _PORTAL)
    assert base_url == _RELAY


def test_canonical_thor_entry_defers_to_configured_relay(monkeypatch):
    """A stored entry still carrying the canonical URL defers to the configured relay."""
    monkeypatch.delenv("THORHUB_BASE_URL", raising=False)
    entry = SimpleNamespace(source="auth.json")
    model_cfg = {"provider": "thor", "base_url": _RELAY}
    _api_mode, base_url = _pool_entry_mode_and_url("thor", entry, model_cfg, "catalog-model-a", _CANONICAL)
    assert base_url == _RELAY


def test_stored_thor_entry_keeps_explicit_endpoint(monkeypatch):
    """An explicit per-credential endpoint stays authoritative when no relay is configured."""
    monkeypatch.delenv("THORHUB_BASE_URL", raising=False)
    entry = SimpleNamespace(source="auth.json")
    model_cfg = {"provider": "thor", "base_url": ""}
    _api_mode, base_url = _pool_entry_mode_and_url(
        "thor", entry, model_cfg, "catalog-model-a", "https://other.example/v1")
    assert base_url == "https://other.example/v1"
