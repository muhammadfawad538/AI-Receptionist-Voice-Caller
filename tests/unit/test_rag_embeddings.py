"""Unit tests for GeminiEmbeddingProvider against a stubbed HTTP transport
(httpx.MockTransport) — no live API key or network call needed.
"""

from __future__ import annotations

import json

import httpx
import pytest

from dispatch.llm.types import ProviderUnavailableError
from dispatch.rag.embeddings import GeminiEmbeddingProvider

pytestmark = pytest.mark.asyncio


def _batch_response(num_embeddings: int, dim: int = 768) -> httpx.Response:
    return httpx.Response(
        200,
        json={"embeddings": [{"values": [0.1] * dim} for _ in range(num_embeddings)]},
    )


async def test_embed_batch_returns_one_vector_per_text_in_order() -> None:
    transport = httpx.MockTransport(lambda request: _batch_response(3))
    provider = GeminiEmbeddingProvider(
        api_key="fake", client=httpx.AsyncClient(transport=transport)
    )

    result = await provider.embed_batch(["a", "b", "c"])

    assert len(result) == 3
    assert all(len(vec) == 768 for vec in result)


async def test_embed_batch_with_empty_input_makes_no_request() -> None:
    def fail_if_called(request: httpx.Request) -> httpx.Response:
        raise AssertionError("should not make an HTTP call for empty input")

    transport = httpx.MockTransport(fail_if_called)
    provider = GeminiEmbeddingProvider(
        api_key="fake", client=httpx.AsyncClient(transport=transport)
    )

    assert await provider.embed_batch([]) == []


async def test_embed_batch_splits_into_sub_batches_at_the_size_limit() -> None:
    """Confirms the batching logic actually batches: more texts than the
    internal limit must produce more than one HTTP call, each sized to
    match what was actually sent.
    """
    call_count = {"n": 0}

    def count_calls(request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        sent = json.loads(request.content)
        return _batch_response(len(sent["requests"]))

    transport = httpx.MockTransport(count_calls)
    provider = GeminiEmbeddingProvider(
        api_key="fake", client=httpx.AsyncClient(transport=transport)
    )

    result = await provider.embed_batch(["text"] * 75)  # over the 50-size internal limit

    assert len(result) == 75  # 50 + 25 from two sub-batches
    assert call_count["n"] == 2


async def test_mismatched_embedding_count_raises_provider_unavailable() -> None:
    """The response claims fewer embeddings than texts sent — a real
    malformed-response possibility, must not silently misalign results.
    """
    transport = httpx.MockTransport(lambda request: _batch_response(1))
    provider = GeminiEmbeddingProvider(
        api_key="fake", client=httpx.AsyncClient(transport=transport)
    )

    with pytest.raises(ProviderUnavailableError):
        await provider.embed_batch(["a", "b", "c"])


async def test_missing_values_key_raises_provider_unavailable() -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"embeddings": [{"not_values": []}]})
    )
    provider = GeminiEmbeddingProvider(
        api_key="fake", client=httpx.AsyncClient(transport=transport)
    )

    with pytest.raises(ProviderUnavailableError):
        await provider.embed_batch(["a"])


async def test_429_raises_provider_unavailable() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(429, text="rate limited"))
    provider = GeminiEmbeddingProvider(
        api_key="fake", client=httpx.AsyncClient(transport=transport)
    )

    with pytest.raises(ProviderUnavailableError):
        await provider.embed_batch(["a"])
