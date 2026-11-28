"""Builds a real `Gateway` from `Settings` — the one place that turns
config (API keys, model names) into live `LLMProvider` instances and a
`Router`. M4's agent nodes import `build_gateway`, not the individual
provider classes; everything else in this package is provider-agnostic by
construction (see docs/adr/0008).
"""

from __future__ import annotations

from dispatch.config import Settings
from dispatch.llm.gateway import Gateway
from dispatch.llm.protocol import LLMProvider
from dispatch.llm.providers.gemini import GeminiProvider
from dispatch.llm.providers.groq import GroqProvider
from dispatch.llm.router import ModelTier, Router, TaskType

# Every task type routes to the FAST tier for now — M2 only has one real
# task (classify_call_intent). A REASONING tier and its own task-type
# entries get added here when a module that needs a stronger model (e.g.
# M4's diagnosis drafting) actually exists — not speculatively now.
_TASK_TIERS: dict[TaskType, ModelTier] = {
    TaskType.CLASSIFY_CALL_INTENT: ModelTier.FAST,
}


class GatewayConfigurationError(Exception):
    """Raised at startup, not mid-call, if the configured providers/models
    can't actually be assembled — the same fail-fast principle as
    `db.session.create_engine`.
    """


def build_gateway(settings: Settings) -> Gateway:
    providers: list[LLMProvider] = []
    provider_models: dict[str, dict[ModelTier, str]] = {}

    if settings.groq_api_key is not None:
        if settings.groq_fast_model is None:
            raise GatewayConfigurationError(
                "GROQ_API_KEY is set but GROQ_FAST_MODEL is not — see .env.example."
            )
        providers.append(
            GroqProvider(
                api_key=settings.groq_api_key.get_secret_value(),
                request_timeout_seconds=settings.llm_request_timeout_seconds,
            )
        )
        provider_models["groq"] = {ModelTier.FAST: settings.groq_fast_model}

    if settings.gemini_api_key is not None:
        if settings.gemini_fast_model is None:
            raise GatewayConfigurationError(
                "GEMINI_API_KEY is set but GEMINI_FAST_MODEL is not — see .env.example."
            )
        providers.append(
            GeminiProvider(
                api_key=settings.gemini_api_key.get_secret_value(),
                request_timeout_seconds=settings.llm_request_timeout_seconds,
            )
        )
        provider_models["gemini"] = {ModelTier.FAST: settings.gemini_fast_model}

    if not providers:
        raise GatewayConfigurationError(
            "No LLM provider is configured. Set GROQ_API_KEY and/or GEMINI_API_KEY "
            "(plus the matching *_FAST_MODEL) in .env — see .env.example."
        )

    router = Router(task_tiers=_TASK_TIERS, provider_models=provider_models)
    return Gateway(providers, router)
