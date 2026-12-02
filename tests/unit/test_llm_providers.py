"""Unit tests for the Groq and Gemini adapters, against a stubbed HTTP
transport (httpx.MockTransport) — no live API key or network call needed.
Covers the contract every provider adapter must follow: success,
malformed/non-schema-matching output, and transient failure (HTTP error,
timeout) each map to the right exception type.
"""

from __future__ import annotations

import json

import httpx
import pytest

from dispatch.llm.providers.gemini import GeminiProvider
from dispatch.llm.providers.groq import GroqProvider
from dispatch.llm.providers.openai import OpenAIProvider
from dispatch.llm.schemas import CallIntentClassification
from dispatch.llm.types import (
    Message,
    ProviderUnavailableError,
    Role,
    StructuredOutputValidationError,
)

VALID_CLASSIFICATION = {"intent": "emergency", "urgency": "emergency", "confidence": 0.9}
MESSAGES = [
    Message(role=Role.SYSTEM, content="You are a classifier."),
    Message(role=Role.USER, content="My furnace smells like gas."),
]


def _groq_success_response(content: dict[str, object]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": json.dumps(content)}}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
        },
    )


def _gemini_success_response(content: dict[str, object]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"parts": [{"text": json.dumps(content)}]}}],
            "usageMetadata": {
                "promptTokenCount": 50,
                "candidatesTokenCount": 10,
                "totalTokenCount": 60,
            },
        },
    )


@pytest.mark.asyncio
async def test_groq_success_returns_validated_result() -> None:
    transport = httpx.MockTransport(lambda request: _groq_success_response(VALID_CLASSIFICATION))
    provider = GroqProvider(api_key="fake", client=httpx.AsyncClient(transport=transport))

    result = await provider.generate_structured(
        messages=MESSAGES, response_model=CallIntentClassification, model="llama-test"
    )

    assert result.data.intent == "emergency"
    assert result.provider == "groq"
    assert result.usage is not None
    assert result.usage.total_tokens == 60


@pytest.mark.asyncio
async def test_groq_malformed_json_raises_structured_output_validation_error() -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, json={"choices": [{"message": {"content": "not valid json at all"}}]}
        )
    )
    provider = GroqProvider(api_key="fake", client=httpx.AsyncClient(transport=transport))

    with pytest.raises(StructuredOutputValidationError):
        await provider.generate_structured(
            messages=MESSAGES, response_model=CallIntentClassification, model="llama-test"
        )


@pytest.mark.asyncio
async def test_groq_schema_mismatch_raises_structured_output_validation_error() -> None:
    bad_shape = {"intent": "not_a_real_intent", "urgency": "normal", "confidence": 0.5}
    transport = httpx.MockTransport(lambda request: _groq_success_response(bad_shape))
    provider = GroqProvider(api_key="fake", client=httpx.AsyncClient(transport=transport))

    with pytest.raises(StructuredOutputValidationError):
        await provider.generate_structured(
            messages=MESSAGES, response_model=CallIntentClassification, model="llama-test"
        )


@pytest.mark.asyncio
async def test_groq_429_raises_provider_unavailable() -> None:
    """The exact real-world constraint this project is built around: a
    free-tier rate limit must be a distinguishable, typed condition the
    gateway's fallback/circuit-breaker logic can act on.
    """
    transport = httpx.MockTransport(lambda request: httpx.Response(429, text="rate limit exceeded"))
    provider = GroqProvider(api_key="fake", client=httpx.AsyncClient(transport=transport))

    with pytest.raises(ProviderUnavailableError):
        await provider.generate_structured(
            messages=MESSAGES, response_model=CallIntentClassification, model="llama-test"
        )


@pytest.mark.asyncio
async def test_groq_timeout_raises_provider_unavailable() -> None:
    def raise_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("connect timed out")

    transport = httpx.MockTransport(raise_timeout)
    provider = GroqProvider(api_key="fake", client=httpx.AsyncClient(transport=transport))

    with pytest.raises(ProviderUnavailableError):
        await provider.generate_structured(
            messages=MESSAGES, response_model=CallIntentClassification, model="llama-test"
        )


@pytest.mark.asyncio
async def test_openai_success_returns_validated_result() -> None:
    """OpenAIProvider (docs/adr/0023) shares its entire implementation
    with GroqProvider via `_openai_compatible.OpenAICompatibleProvider` —
    this test (and the ones below) exist to prove that sharing didn't
    silently break OpenAI's own request/response shape, same wire format
    as Groq's, not to re-litigate behavior Groq's own tests already cover.
    """
    transport = httpx.MockTransport(lambda request: _groq_success_response(VALID_CLASSIFICATION))
    provider = OpenAIProvider(api_key="fake", client=httpx.AsyncClient(transport=transport))

    result = await provider.generate_structured(
        messages=MESSAGES, response_model=CallIntentClassification, model="gpt-test"
    )

    assert result.data.intent == "emergency"
    assert result.provider == "openai"
    assert result.usage is not None
    assert result.usage.total_tokens == 60


@pytest.mark.asyncio
async def test_openai_429_raises_provider_unavailable() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(429, text="rate limit exceeded"))
    provider = OpenAIProvider(api_key="fake", client=httpx.AsyncClient(transport=transport))

    with pytest.raises(ProviderUnavailableError):
        await provider.generate_structured(
            messages=MESSAGES, response_model=CallIntentClassification, model="gpt-test"
        )


def test_openai_builds_its_own_client_with_explicit_timeout_not_httpx_default() -> None:
    provider = OpenAIProvider(api_key="fake", request_timeout_seconds=42.0)
    assert provider._client.timeout.read == 42.0


@pytest.mark.asyncio
async def test_gemini_success_returns_validated_result() -> None:
    transport = httpx.MockTransport(lambda request: _gemini_success_response(VALID_CLASSIFICATION))
    provider = GeminiProvider(api_key="fake", client=httpx.AsyncClient(transport=transport))

    result = await provider.generate_structured(
        messages=MESSAGES, response_model=CallIntentClassification, model="gemini-test"
    )

    assert result.data.intent == "emergency"
    assert result.provider == "gemini"
    assert result.usage is not None
    assert result.usage.total_tokens == 60


@pytest.mark.asyncio
async def test_gemini_translates_system_message_to_system_instruction() -> None:
    """The adapter-specific translation this module exists to hide from
    call sites: Gemini has no inline "system" role.
    """
    captured_payload: dict[str, object] = {}

    def capture(request: httpx.Request) -> httpx.Response:
        nonlocal captured_payload
        captured_payload = json.loads(request.content)
        return _gemini_success_response(VALID_CLASSIFICATION)

    transport = httpx.MockTransport(capture)
    provider = GeminiProvider(api_key="fake", client=httpx.AsyncClient(transport=transport))

    await provider.generate_structured(
        messages=MESSAGES, response_model=CallIntentClassification, model="gemini-test"
    )

    assert captured_payload["systemInstruction"] == {"parts": [{"text": "You are a classifier."}]}
    assert captured_payload["contents"] == [
        {"role": "user", "parts": [{"text": "My furnace smells like gas."}]}
    ]


@pytest.mark.asyncio
async def test_gemini_503_raises_provider_unavailable() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(503, text="overloaded"))
    provider = GeminiProvider(api_key="fake", client=httpx.AsyncClient(transport=transport))

    with pytest.raises(ProviderUnavailableError):
        await provider.generate_structured(
            messages=MESSAGES, response_model=CallIntentClassification, model="gemini-test"
        )


def test_groq_builds_its_own_client_with_explicit_timeout_not_httpx_default() -> None:
    """Found live: httpx's own default timeout is 5s, too short for a real
    LLM completion. When no client is injected, the provider MUST pass an
    explicit timeout rather than silently falling back to that default.
    """
    provider = GroqProvider(api_key="fake", request_timeout_seconds=42.0)
    assert provider._client.timeout.read == 42.0


def test_gemini_builds_its_own_client_with_explicit_timeout_not_httpx_default() -> None:
    provider = GeminiProvider(api_key="fake", request_timeout_seconds=42.0)
    assert provider._client.timeout.read == 42.0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "malformed_parts",
    [
        [None],
        ["just a string, not a dict"],
        [],
        [{"not_text": "wrong key"}],
    ],
)
async def test_gemini_malformed_parts_raises_cleanly_not_a_crash(
    malformed_parts: list[object],
) -> None:
    """Found via review: parts[0].get("text") used to crash with
    AttributeError/TypeError on a malformed shape instead of raising the
    typed error this module promises every call site.
    """
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, json={"candidates": [{"content": {"parts": malformed_parts}}]}
        )
    )
    provider = GeminiProvider(api_key="fake", client=httpx.AsyncClient(transport=transport))

    with pytest.raises(StructuredOutputValidationError):
        await provider.generate_structured(
            messages=MESSAGES, response_model=CallIntentClassification, model="gemini-test"
        )
