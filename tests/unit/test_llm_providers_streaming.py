"""Unit tests for GroqProvider.generate_stream, against a stubbed HTTP
transport (httpx.MockTransport) — no live API key or network call needed.
Same reasoning as test_llm_providers.py, for the streaming contract
(StreamingLLMProvider) instead of generate_structured.
"""

from __future__ import annotations

import httpx
import pytest

from dispatch.llm.providers.groq import GroqProvider
from dispatch.llm.providers.openai import OpenAIProvider
from dispatch.llm.types import Message, ProviderUnavailableError, Role

MESSAGES = [Message(role=Role.USER, content="phrase a response")]


def _sse_body(*json_lines: str) -> bytes:
    return "".join(f"data: {line}\n\n" for line in (*json_lines, "[DONE]")).encode()


@pytest.mark.asyncio
async def test_generate_stream_yields_each_delta_in_order() -> None:
    body = _sse_body(
        '{"choices":[{"delta":{"content":"Hello"}}]}',
        '{"choices":[{"delta":{"content":" there"}}]}',
        '{"choices":[{"delta":{"content":"."}}]}',
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    provider = GroqProvider(api_key="fake", client=httpx.AsyncClient(transport=transport))

    chunks = [c async for c in provider.generate_stream(messages=MESSAGES, model="fake-model")]

    assert chunks == ["Hello", " there", "."]


@pytest.mark.asyncio
async def test_generate_stream_skips_lines_with_no_content_delta() -> None:
    """A real stream includes non-content deltas too (e.g. the first chunk
    is often just {"role": "assistant"} with no content) — these must be
    silently skipped, not yielded as empty strings or crash the parser.
    """
    body = _sse_body(
        '{"choices":[{"delta":{"role":"assistant"}}]}',
        '{"choices":[{"delta":{"content":"actual text"}}]}',
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    provider = GroqProvider(api_key="fake", client=httpx.AsyncClient(transport=transport))

    chunks = [c async for c in provider.generate_stream(messages=MESSAGES, model="fake-model")]

    assert chunks == ["actual text"]


@pytest.mark.asyncio
async def test_generate_stream_translates_an_http_error_to_provider_unavailable() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(503, text="overloaded"))
    provider = GroqProvider(api_key="fake", client=httpx.AsyncClient(transport=transport))

    with pytest.raises(ProviderUnavailableError):
        async for _ in provider.generate_stream(messages=MESSAGES, model="fake-model"):
            pass


@pytest.mark.asyncio
async def test_generate_stream_translates_a_timeout_to_provider_unavailable() -> None:
    def _raise_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    transport = httpx.MockTransport(_raise_timeout)
    provider = GroqProvider(api_key="fake", client=httpx.AsyncClient(transport=transport))

    with pytest.raises(ProviderUnavailableError):
        async for _ in provider.generate_stream(messages=MESSAGES, model="fake-model"):
            pass


@pytest.mark.asyncio
async def test_openai_generate_stream_yields_each_delta_in_order() -> None:
    """OpenAIProvider (docs/adr/0023) shares `generate_stream` with
    GroqProvider via `OpenAICompatibleProvider` — one proof this sharing
    didn't break OpenAI's own streaming, not a re-test of Groq's.
    """
    body = _sse_body(
        '{"choices":[{"delta":{"content":"Hello"}}]}',
        '{"choices":[{"delta":{"content":" there"}}]}',
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    provider = OpenAIProvider(api_key="fake", client=httpx.AsyncClient(transport=transport))

    chunks = [c async for c in provider.generate_stream(messages=MESSAGES, model="fake-model")]

    assert chunks == ["Hello", " there"]
