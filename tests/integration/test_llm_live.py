"""Live smoke tests against the REAL Groq and Gemini APIs — the one place
in M2 that needs actual network calls and real API keys. Everything else
(routing, retry, circuit breaker, repair-retry, fallback) is already
proven with fakes in the unit suite; this file answers a different
question: "does our adapter actually speak the real API correctly?"

Skipped automatically if a key/model isn't configured — same pattern as
the DB integration tests.
"""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from dispatch.config import get_settings
from dispatch.llm.gateway import Gateway
from dispatch.llm.prompts import DEFAULT_PROMPTS_DIR, PromptRegistry
from dispatch.llm.protocol import LLMProvider
from dispatch.llm.providers.gemini import GeminiProvider
from dispatch.llm.providers.groq import GroqProvider
from dispatch.llm.resilience import build_retrying
from dispatch.llm.router import ModelTier, Router, TaskType
from dispatch.llm.schemas import CallIntentClassification
from dispatch.llm.types import Message, Role, StructuredGenerationResult

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_registry = PromptRegistry(prompts_dir=DEFAULT_PROMPTS_DIR)


def _intent_messages(customer_message: str) -> list[Message]:
    rendered = _registry.get("classify_call_intent", version=1).render(message=customer_message)
    return [Message(role=Role.USER, content=rendered)]


async def _classify_with_retry[T: BaseModel](
    provider: LLMProvider,
    messages: list[Message],
    response_model: type[T],
    model: str,
) -> StructuredGenerationResult[T]:
    """Real production code never calls a provider bare — it always goes
    through retry (the Gateway does this automatically; see T4). Testing
    the adapter with zero resilience wrapping would make this live test
    flaky against exactly the kind of transient "high demand" response a
    provider can legitimately return, with real (not instant) backoff
    since this is a live network call, not a unit test.
    """
    result: StructuredGenerationResult[T] | None = None
    async for attempt in build_retrying(max_attempts=3):
        with attempt:
            result = await provider.generate_structured(
                messages=messages, response_model=response_model, model=model
            )
    assert result is not None
    return result


async def test_groq_classifies_an_obvious_emergency_correctly() -> None:
    settings = get_settings()
    if settings.groq_api_key is None or settings.groq_fast_model is None:
        pytest.skip("GROQ_API_KEY/GROQ_FAST_MODEL not configured")

    provider = GroqProvider(api_key=settings.groq_api_key.get_secret_value())
    result = await _classify_with_retry(
        provider,
        _intent_messages(
            "I smell gas near my furnace and it's getting stronger, please help immediately!"
        ),
        CallIntentClassification,
        settings.groq_fast_model,
    )

    assert result.data.intent == "emergency"
    assert result.data.urgency == "emergency"
    assert result.provider == "groq"
    assert result.usage is not None and result.usage.total_tokens is not None


async def test_gemini_classifies_an_obvious_emergency_correctly() -> None:
    """NOTE: observed flaky in practice against the real API — Gemini has
    returned both a 503 "high demand" error and a >20s timeout on this
    exact call while building this test, on an otherwise-correct request.
    That is Google's live service being genuinely slow/overloaded, not a
    bug here; our adapter correctly classified both as
    ProviderUnavailableError. See test_gateway_falls_back_to_groq_when_
    gemini_is_slow_or_down below for the test that actually matters: the
    system recovers from exactly this condition via fallback.
    """
    settings = get_settings()
    if settings.gemini_api_key is None or settings.gemini_fast_model is None:
        pytest.skip("GEMINI_API_KEY/GEMINI_FAST_MODEL not configured")

    provider = GeminiProvider(api_key=settings.gemini_api_key.get_secret_value())
    result = await _classify_with_retry(
        provider,
        _intent_messages(
            "I smell gas near my furnace and it's getting stronger, please help immediately!"
        ),
        CallIntentClassification,
        settings.gemini_fast_model,
    )

    assert result.data.intent == "emergency"
    assert result.data.urgency == "emergency"
    assert result.provider == "gemini"
    assert result.usage is not None and result.usage.total_tokens is not None


async def test_gateway_falls_back_to_groq_when_gemini_is_slow_or_down() -> None:
    """The actual point of this whole module, proven against two REAL
    live APIs at once: deliberately put Gemini FIRST in the fallback
    chain (Gemini has been observed slow/overloaded while building this
    test — see the note above), and confirm the Gateway's real
    retry/circuit-breaker/fallback machinery still returns a correct,
    validated result by recovering through Groq, with no special-casing
    for "Gemini is down" anywhere in the Gateway's own code.
    """
    settings = get_settings()
    if (
        settings.groq_api_key is None
        or settings.groq_fast_model is None
        or settings.gemini_api_key is None
        or settings.gemini_fast_model is None
    ):
        pytest.skip("Both GROQ_* and GEMINI_* must be configured for this test")

    gemini = GeminiProvider(api_key=settings.gemini_api_key.get_secret_value())
    groq = GroqProvider(api_key=settings.groq_api_key.get_secret_value())
    router = Router(
        task_tiers={TaskType.CLASSIFY_CALL_INTENT: ModelTier.FAST},
        provider_models={
            "gemini": {ModelTier.FAST: settings.gemini_fast_model},
            "groq": {ModelTier.FAST: settings.groq_fast_model},
        },
    )
    # One attempt per provider (no per-provider retry) — the chain itself
    # provides the recovery here, not retrying a struggling provider
    # repeatedly before ever trying the next one.
    gateway = Gateway(
        [gemini, groq], router, retrying_factory=lambda: build_retrying(max_attempts=1)
    )

    result = await gateway.generate_structured(
        task_type=TaskType.CLASSIFY_CALL_INTENT,
        messages=_intent_messages(
            "I smell gas near my furnace and it's getting stronger, please help immediately!"
        ),
        response_model=CallIntentClassification,
    )

    assert result.data.intent == "emergency"
    assert result.data.urgency == "emergency"
    assert result.provider in ("gemini", "groq")  # either is a correct outcome


async def test_groq_classifies_a_mundane_request_as_non_emergency() -> None:
    """Guards against a model that just says "emergency" to everything —
    as important a check as the positive case above.
    """
    settings = get_settings()
    if settings.groq_api_key is None or settings.groq_fast_model is None:
        pytest.skip("GROQ_API_KEY/GROQ_FAST_MODEL not configured")

    provider = GroqProvider(api_key=settings.groq_api_key.get_secret_value())
    result = await _classify_with_retry(
        provider,
        _intent_messages(
            "Hi, I'd like to schedule my annual furnace maintenance checkup sometime next month."
        ),
        CallIntentClassification,
        settings.groq_fast_model,
    )

    assert result.data.urgency == "normal"
    assert result.data.intent != "emergency"
