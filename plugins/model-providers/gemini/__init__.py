"""Google AI Studio (Gemini) provider profile."""

from typing import Any

from agent.gemini_model_family import build_gemini_thinking_config
from agent.gemini_urls import is_gemini_openai_compat_base_url
from agent.reasoning_effort import bare_gemini_model_id
from providers import register_provider
from providers.base import ProviderProfile

_BUDGETS = {"xhigh": 262_144, "max": 1_048_576, "ultra": 1_048_576}


class GeminiProfile(ProviderProfile):
    """Gemini native thinking config + long-decode budget on the native surface."""

    def build_extra_body(self, *, model=None, reasoning_config=None, base_url=None, **context) -> dict[str, Any]:
        config = build_gemini_thinking_config(model or "", reasoning_config)
        if not config:
            return {}
        # Hydrogen takes xhigh; Argon/Carbon 400 on it (clamped to high in core).
        effort = str((reasoning_config or {}).get("effort", "") or "").strip().lower()
        bare = bare_gemini_model_id(model or "").lower()
        if "hydrogen" in bare and effort in ("xhigh", "max", "ultra") and reasoning_config.get("enabled") is not False:
            config = {**config, "thinkingLevel": "xhigh"}
        body: dict[str, Any] = {"thinking_config": config}
        if not is_gemini_openai_compat_base_url(base_url or ""):
            budget = _BUDGETS.get(effort)
            if budget and reasoning_config.get("enabled") is not False:
                body["max_output_tokens"] = budget
        return body


gemini = GeminiProfile(
    name="gemini", aliases=("google", "google-gemini", "google-ai-studio"),
    env_vars=("GOOGLE_API_KEY", "GEMINI_API_KEY"), display_name="Google AI Studio",
    description="Google AI Studio (Native Gemini API)", signup_url="https://aistudio.google.com/app/apikey",
    fallback_models=("gemini-3.8-flash", "gemini-3.1-pro-preview"),
    base_url="https://generativelanguage.googleapis.com/v1beta",
    default_aux_model="gemini-3.8-flash",
)

register_provider(gemini)
