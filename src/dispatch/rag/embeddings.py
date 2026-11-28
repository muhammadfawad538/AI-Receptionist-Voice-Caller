"""Embedding provider: turns chunk text into vectors for pgvector.

Deliberately NOT routed through M2's full Gateway (provider router +
fallback chain): Gemini currently offers exactly one embedding model
(`gemini-embedding-001`, confirmed live — see docs/adr/0009), so there is
no second provider to fall back to. Building the multi-provider
abstraction now, with nothing to abstract over, would be speculative
complexity. What DOES carry over from M2 — because embedding calls hit
the same free-tier rate limits as chat completions — is the retry policy
and circuit breaker from `dispatch.llm.resilience`, reused directly by
whatever calls `embed_batch` (the ingestion pipeline, T2's next piece).

Batching, not one call per chunk: Gemini's `batchEmbedContents` (confirmed
live) embeds many texts in a single request — a real document with dozens
of chunks would otherwise burn dozens of individual rate-limited requests.
"""

from __future__ import annotations

from typing import Protocol

import httpx

from dispatch.llm.providers._http import post_json_or_raise
from dispatch.llm.types import ProviderUnavailableError

_EMBEDDING_MODEL = "gemini-embedding-001"
# Conservative, not from a documented hard limit we've confirmed — large
# enough to batch a typical document's chunks in one or two calls, small
# enough that we're not betting on an unconfirmed maximum.
_MAX_BATCH_SIZE = 50


class EmbeddingProvider(Protocol):
    name: str

    async def embed_batch(self, texts: list[str]) -> list[list[float]]: ...


def _api_url(api_key: str) -> str:
    return (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{_EMBEDDING_MODEL}:batchEmbedContents?key={api_key}"
    )


class GeminiEmbeddingProvider:
    """Implements `EmbeddingProvider` structurally — same Protocol pattern
    as M2's `LLMProvider` (see llm/protocol.py).
    """

    name = "gemini"

    def __init__(
        self,
        api_key: str,
        *,
        client: httpx.AsyncClient | None = None,
        request_timeout_seconds: float = 20.0,
        dimensions: int = 768,
    ) -> None:
        self._api_key = api_key
        self._dimensions = dimensions
        self._client = client or httpx.AsyncClient(timeout=request_timeout_seconds)

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """Returns one embedding vector per input text, in the same order.
        Splits into sub-batches of `_MAX_BATCH_SIZE` internally — callers
        never need to think about the provider's batch limits.
        """
        if not texts:
            return []

        all_embeddings: list[list[float]] = []
        for start in range(0, len(texts), _MAX_BATCH_SIZE):
            batch = texts[start : start + _MAX_BATCH_SIZE]
            all_embeddings.extend(await self._embed_one_batch(batch))
        return all_embeddings

    async def _embed_one_batch(self, texts: list[str]) -> list[list[float]]:
        payload = {
            "requests": [
                {
                    "model": f"models/{_EMBEDDING_MODEL}",
                    "content": {"parts": [{"text": text}]},
                    "outputDimensionality": self._dimensions,
                }
                for text in texts
            ]
        }

        body = await post_json_or_raise(
            self.name,
            lambda: self._client.post(_api_url(self._api_key), json=payload),
        )

        embeddings = body.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != len(texts):
            raise ProviderUnavailableError(
                self.name,
                f"expected {len(texts)} embeddings in response, "
                f"got {len(embeddings) if isinstance(embeddings, list) else 'non-list'}",
            )

        result: list[list[float]] = []
        for item in embeddings:
            values = item.get("values") if isinstance(item, dict) else None
            if not isinstance(values, list):
                raise ProviderUnavailableError(self.name, "embedding item missing 'values'")
            result.append(values)
        return result
