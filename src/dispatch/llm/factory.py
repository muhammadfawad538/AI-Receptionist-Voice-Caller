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
from dispatch.llm.providers.openai import OpenAIProvider
from dispatch.llm.router import ModelTier, Router, TaskType
from dispatch.observability.tracing import build_langfuse_client

# Every task type routes to the FAST tier for now. A REASONING tier and
# its own task-type entries get added here when a module that needs a
# stronger model (e.g. M4's diagnosis drafting) actually exists — not
# speculatively now.
#
# Found live, via M3 T5's real end-to-end test (not a unit test — those
# used their own hand-built Router, which masked this): adding a new
# TaskType to router.py is NOT enough on its own. It must ALSO be
# registered here, or the real factory-built Gateway raises RoutingError
# the first time anything actually calls it. Every TaskType member must
# have an entry below — that's the contract this dict is standing in for;
# there is no automated check that it stays complete when a new TaskType
# is added, so this comment is the warning until one exists.
_TASK_TIERS: dict[TaskType, ModelTier] = {
    TaskType.CLASSIFY_CALL_INTENT: ModelTier.FAST,
    TaskType.RERANK_CHUNKS: ModelTier.FAST,
    TaskType.ANSWER_WITH_CITATIONS: ModelTier.FAST,
    TaskType.SELECT_PRICE_BOOK_ITEM: ModelTier.FAST,
    TaskType.PHRASE_TURN_RESPONSE: ModelTier.FAST,
    TaskType.SUMMARIZE_CALL_HISTORY: ModelTier.FAST,
    TaskType.JUDGE_GROUNDEDNESS: ModelTier.FAST,
}


class GatewayConfigurationError(Exception):
    """Raised at startup, not mid-call, if the configured providers/models
    can't actually be assembled — the same fail-fast principle as
    `db.session.create_engine`.
    """


def build_gateway(settings: Settings) -> Gateway:
    providers: list[LLMProvider] = []
    provider_models: dict[str, dict[ModelTier, str]] = {}

    # Checked FIRST, so when configured it's tried before Groq/Gemini on
    # every call (docs/adr/0023) — the whole point of this opt-in, paid
    # provider is lower/more consistent latency than the free tiers under
    # load, which only matters if it's the primary path, not a fallback
    # that's never reached while the free providers are still healthy.
    if settings.openai_api_key is not None:
        if settings.openai_fast_model is None:
            raise GatewayConfigurationError(
                "OPENAI_API_KEY is set but OPENAI_FAST_MODEL is not — see .env.example."
            )
        providers.append(
            OpenAIProvider(
                api_key=settings.openai_api_key.get_secret_value(),
                request_timeout_seconds=settings.llm_request_timeout_seconds,
            )
        )
        provider_models["openai"] = {ModelTier.FAST: settings.openai_fast_model}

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
    # Built here, not accepted as a parameter — every existing call site
    # (M3-M7's own real end-to-end tests included) gets tracing for free
    # the moment LANGFUSE_* is configured, with zero changes elsewhere,
    # the same "fails gracefully, no special-casing at call sites"
    # pattern as every other optional provider (docs/adr/0016).
    tracer = build_langfuse_client(settings)
    return Gateway(providers, router, tracer=tracer)
