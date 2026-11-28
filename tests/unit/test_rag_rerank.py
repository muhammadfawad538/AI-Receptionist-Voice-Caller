"""Unit tests for rerank_candidates — fake Gateway/provider, no real
network call. Proves the reordering logic and the "model omitted a
candidate" defensive behavior.
"""

from __future__ import annotations

import uuid
from datetime import date

import pytest
from pydantic import BaseModel

from dispatch.llm.gateway import Gateway
from dispatch.llm.router import ModelTier, Router, TaskType
from dispatch.llm.types import GenerationUsage, Message, StructuredGenerationResult
from dispatch.rag.rerank import rerank_candidates
from dispatch.rag.schemas import RerankResult
from dispatch.rag.search import SearchResult


class FakeProvider:
    name = "fake"

    def __init__(self, rerank_response: dict[str, object]) -> None:
        self._response = rerank_response
        self.calls: list[list[Message]] = []

    async def generate_structured(
        self,
        *,
        messages: list[Message],
        response_model: type[BaseModel],
        model: str,
        max_tokens: int | None = None,
    ) -> StructuredGenerationResult[RerankResult]:
        self.calls.append(messages)
        return StructuredGenerationResult(
            data=response_model.model_validate(self._response),
            provider=self.name,
            model=model,
            usage=GenerationUsage(total_tokens=10),
        )


def _router() -> Router:
    return Router(
        task_tiers={
            TaskType.RERANK_CHUNKS: ModelTier.FAST,
            TaskType.ANSWER_WITH_CITATIONS: ModelTier.FAST,
        },
        provider_models={"fake": {ModelTier.FAST: "fake-model"}},
    )


def _result(content: str) -> SearchResult:
    return SearchResult(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        content=content,
        document_title="Test Manual",
        document_version="v1",
        document_effective_date=date(2026, 1, 1),
        rrf_score=0.5,
        dense_rank=1,
        fts_rank=None,
    )


@pytest.mark.asyncio
async def test_rerank_reorders_by_relevance_score() -> None:
    candidates = [_result("low relevance"), _result("high relevance"), _result("mid relevance")]
    provider = FakeProvider(
        {
            "scores": [
                {"chunk_index": 0, "relevance_score": 0.1},
                {"chunk_index": 1, "relevance_score": 0.9},
                {"chunk_index": 2, "relevance_score": 0.5},
            ]
        }
    )
    gateway = Gateway([provider], _router())

    reranked = await rerank_candidates(gateway, "some query", candidates)

    assert [r.content for r in reranked] == ["high relevance", "mid relevance", "low relevance"]


@pytest.mark.asyncio
async def test_rerank_treats_omitted_candidate_as_least_relevant_not_dropped() -> None:
    """The model only scored 2 of 3 candidates — the omitted one must
    still be present in the output, just ranked last, not dropped.
    """
    candidates = [_result("scored high"), _result("never scored"), _result("scored low")]
    provider = FakeProvider(
        {
            "scores": [
                {"chunk_index": 0, "relevance_score": 0.9},
                {"chunk_index": 2, "relevance_score": 0.3},
            ]
        }
    )
    gateway = Gateway([provider], _router())

    reranked = await rerank_candidates(gateway, "some query", candidates)

    assert len(reranked) == 3
    assert reranked[-1].content == "never scored"


@pytest.mark.asyncio
async def test_rerank_empty_candidates_makes_no_call() -> None:
    provider = FakeProvider({"scores": []})
    gateway = Gateway([provider], _router())

    result = await rerank_candidates(gateway, "query", [])

    assert result == []
    assert len(provider.calls) == 0
