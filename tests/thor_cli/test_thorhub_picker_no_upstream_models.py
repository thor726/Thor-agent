"""The ThorHub picker must only offer models ThorHub actually sells.

History: ``_PROVIDER_MODELS["thor"]`` used to be derived from
``OPENROUTER_MODELS``, so the offline fallback (and the manifest generated
from it) offered 59 models — 49 of which ThorHub does not sell, including
the delisted ``google/gemini-4-argon`` and upstream-only ``gpt-6.2-astra``,
``claude-fable-5.2`` and ``muse-spark-1.3``. Picking one risks ThorHub's
off-catalog penalty (1,000,000 flat + 1,000,000 tokens per request), so the
fallback is now an explicit list of ThorHub's live catalog and these tests
pin it: the static row and the published manifest must match the live
catalog exactly, and no upstream-only or delisted id may appear in either.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

# ThorHub's live catalog, verified 2026-12-10 via GET /portal/models
# (https://llm.thormarket.site/portal/models — public, no key; 22 models,
# all active). Bare ids: the picker normalizes vendor prefixes away.
LIVE_THORHUB_BARE_IDS = {
    "auto",
    "deepseek-v4-flash",
    "deepseek-v4-flash-0731",
    "deepseek-v4-flash-vision-exp",
    "deepseek-v4-mod",
    "deepseek-v4-pro",
    "deepseek-v4.1-flash",
    "deepseek-v4.1-flash-1017",
    "deepseek-v4.1-flash-1017-mod",
    "deepseek-v4.1-flash-mod",
    "glm-5.2",
    "glm-5.2-mod",
    "glm-5.3",
    "glm-5.3-flash",
    "glm-5.3-flash-mod",
    "glm-5.3-mod",
    "kimi-k2.7-code",
    "kimi-k2.7-code-highspeed",
    "kimi-k2.8",
    "mimo-v2.5-pro",
    "mimo-v2.6-flash",
    "mimo-v2.6-pro",
}

# Delisted from upstream v1.0.0's OPENROUTER_MODELS but still sold by
# ThorHub — kept deliberately. If ThorHub delists one, remove it here too.
CONFLICT_BARE_IDS = {"deepseek-v4-flash-0731", "glm-5.2", "mimo-v2.5-pro"}

# Must never appear in the ThorHub picker: delisted by ThorHub, never sold
# by ThorHub, or upstream-only. Bare forms (the picker strips prefixes).
DENIED_BARE_IDS = {
    # Delisted by ThorHub itself (2026-12-10).
    "gemini-4-argon",
    # Upstream v1.0.0 additions ThorHub never sold.
    "gemini-4-neon",
    "gemini-4-hydrogen",
    "gemini-4-carbon",
    "gpt-6.2-astra",
    "gpt-6.2-astra-pro",
    "gpt-6.2-sol",
    "gpt-6.2-sol-pro",
    "gpt-6-luna",
    "gpt-6-luna-pro",
    "gpt-6.1-terra",
    "gpt-6-astra",
    "gpt-6-sol",
    "claude-mythos-5.2",
    "claude-fable-5.2",
    "claude-fable-5.1",
    "claude-fable-5",
    "claude-opus-5.5",
    "claude-sonnet-5.5",
    "claude-haiku-5.5",
    "claude-opus-5",
    "claude-sonnet-5",
    "claude-haiku-4.5",
    "claude-opus-4.8",
    "ergo-1.0",
    "minimax-m4",
    "minimax-m3.1-flash",
    "minimax-m3",
    "qwen4-35b-a3b",
    # In the old 59-model fallback but never sold by ThorHub.
    "muse-spark-1.2",
    "muse-spark-1.3",
    "muse-spark-1.2-contributor",
    "muse-spark-1.3-contributor",
    "grok-4.6",
    "grok-4.7",
    "kimi-k3",
    "qwen3.8-flash",
    "qwen3.8-max-0902",
    "nemotron-3-super-120b-a12b",
    "fugu-ultra",
    "space-bunny-alpha",
    "step-3.7-flash",
    "hy3",
    "hy4-preview",
    "solar-mini4",
    "solar-pro4",
    "gemini-3.1-pro-preview",
    "gemini-3.7-flash",
    "gemini-3.8-flash",
    "gpt-5.4-mini",
    "gpt-5.5",
    "gpt-5.5-pro",
    "deepseek-v4-pro-0813",
    "glm-5.3-flashx",
    "mimo-v2.6-pro-ultraspeed",
}

THORHUB_PORTAL_MODELS_URL = "https://llm.thormarket.site/portal/models"


def _bare(mid: str) -> str:
    """Vendor-prefixed id -> bare id (the flat ThorHub namespace)."""
    return mid.split("/", 1)[-1] if "/" in mid else mid


def _static_thor_row() -> list[str]:
    from thor_cli.models_catalog_static import _PROVIDER_MODELS

    return list(_PROVIDER_MODELS["thor"])


def _manifest_thor_ids() -> list[str]:
    repo_root = Path(__file__).resolve().parents[2]
    manifest_path = repo_root / "website" / "static" / "api" / "model-catalog.json"
    if not manifest_path.exists():
        pytest.skip(f"manifest missing at {manifest_path}")
    with open(manifest_path, encoding="utf-8") as fh:
        data = json.load(fh)
    return [entry["id"] for entry in data["providers"]["thor"]["models"]]


def test_static_row_matches_live_thorhub_catalog():
    """The in-repo fallback is exactly ThorHub's live catalog — no more, no less."""
    assert {_bare(mid) for mid in _static_thor_row()} == LIVE_THORHUB_BARE_IDS


def test_manifest_thor_block_matches_live_thorhub_catalog():
    """The published manifest's ThorHub block is exactly the live catalog."""
    assert {_bare(mid) for mid in _manifest_thor_ids()} == LIVE_THORHUB_BARE_IDS


@pytest.mark.parametrize("denied", sorted(DENIED_BARE_IDS))
def test_denied_model_absent_from_thorhub_picker_sources(denied):
    """Upstream-only / delisted ids must not leak into either picker source."""
    assert denied not in {_bare(mid) for mid in _static_thor_row()}
    assert denied not in {_bare(mid) for mid in _manifest_thor_ids()}


def test_gemini_4_argon_delisted_absent_everywhere():
    """gemini-4-argon was delisted by ThorHub (2026-12-10) — it must be gone
    from the static row, the manifest, and the silent default."""
    from thor_cli.models_catalog_static import PREFERRED_SILENT_DEFAULT_MODEL

    assert "gemini-4-argon" not in {_bare(mid) for mid in _static_thor_row()}
    assert "gemini-4-argon" not in {_bare(mid) for mid in _manifest_thor_ids()}
    assert _bare(PREFERRED_SILENT_DEFAULT_MODEL) != "gemini-4-argon"


@pytest.mark.parametrize("kept", sorted(CONFLICT_BARE_IDS))
def test_conflict_models_kept_because_thorhub_still_sells_them(kept):
    """Delisted upstream but still sold by ThorHub — Thor follows ThorHub."""
    assert kept in {_bare(mid) for mid in _static_thor_row()}
    assert kept in {_bare(mid) for mid in _manifest_thor_ids()}


def test_static_row_matches_live_portal_when_reachable():
    """Drift alarm: when ThorHub is reachable, its live catalog must equal the
    in-repo row. Skipped offline (ThorHub was down 2026-12-08..10). If this
    fails, update ``_PROVIDER_MODELS["thor"]`` and regenerate the manifest
    with ``python scripts/build_model_catalog.py``."""
    # The portal is bot-gated: bare urllib's default UA gets a 403, so send
    # Thor's own UA like the manifest fetcher does (model_catalog.py:129).
    from thor_cli.version_info import thor_user_agent

    req = urllib.request.Request(
        THORHUB_PORTAL_MODELS_URL,
        headers={"Accept": "application/json", "User-Agent": thor_user_agent()},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.load(resp)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        pytest.skip("ThorHub portal unreachable")
    live_active = {
        str(entry["id"])
        for entry in payload.get("data", [])
        if isinstance(entry, dict) and entry.get("active", True)
    }
    assert live_active == {_bare(mid) for mid in _static_thor_row()}, (
        "ThorHub live catalog drifted from _PROVIDER_MODELS['thor'] — "
        "refresh the row and regenerate website/static/api/model-catalog.json"
    )
