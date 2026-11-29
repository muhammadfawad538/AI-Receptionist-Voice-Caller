"""Unit tests for answer_with_citations — fake Gateway/provider, no real
network call. Proves citation-index resolution and the out-of-range
(hallucinated citation) failure mode.
"""

from __future__ import annotations

import uuid
from datetime import date

import pytest
from pydantic import BaseModel, ValidationError

from dispatch.llm.gateway import Gateway
from dispatch.llm.router import ModelTier, Router, TaskType
from dispatch.llm.types import GenerationUsage, Message, StructuredGenerationResult
from dispatch.rag.answer import answer_with_citations
from dispatch.rag.schemas import CitationValidationError, GroundedAnswer
from dispatch.rag.search import SearchResult


class FakeProvider:
    """Replays a scripted sequence of responses, one per call — lets a
    test script "bad response, then good response" to exercise a repair
    retry, not just a single fixed answer.
    """

    name = "fake"

    def __init__(self, responses: list[dict[str, object]]) -> None:
        self._responses = list(responses)
        self._last_response: dict[str, object] = responses[-1] if responses else {}
        self.calls: list[list[Message]] = []

    async def generate_structured(
        self,
        *,
        messages: list[Message],
        response_model: type[BaseModel],
        model: str,
        max_tokens: int | None = None,
    ) -> StructuredGenerationResult[GroundedAnswer]:
        self.calls.append(messages)
        response = self._responses.pop(0) if self._responses else self._last_response
        return StructuredGenerationResult(
            data=response_model.model_validate(response),
            provider=self.name,
            model=model,
            usage=GenerationUsage(total_tokens=10),
        )


def _router() -> Router:
    return Router(
        task_tiers={TaskType.ANSWER_WITH_CITATIONS: ModelTier.FAST},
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
async def test_answer_resolves_citations_to_real_candidates() -> None:
    candidates = [_result("first passage"), _result("second passage")]
    provider = FakeProvider(
        [{"answer": "Replace the igniter.", "citations": [{"chunk_index": 1}], "confidence": 0.8}]
    )
    gateway = Gateway([provider], _router())

    answer, cited = await answer_with_citations(gateway, "why won't it light", candidates)

    assert answer.answer == "Replace the igniter."
    assert len(cited) == 1
    assert cited[0].content == "second passage"


@pytest.mark.asyncio
async def test_answer_with_out_of_range_citation_raises_after_exhausting_repair_attempts() -> None:
    """The model cites chunk_index 5 on EVERY attempt (never corrects
    itself) — only 2 candidates existed. Pydantic's static schema can't
    catch this on its own (it has no idea how many candidates there
    were), and the repair-retry must give up after its bounded budget,
    not loop forever.
    """
    candidates = [_result("only passage"), _result("second passage")]
    bad_response = {"answer": "Some answer.", "citations": [{"chunk_index": 5}], "confidence": 0.5}
    provider = FakeProvider([bad_response, bad_response])
    gateway = Gateway([provider], _router())

    with pytest.raises(CitationValidationError) as exc_info:
        await answer_with_citations(gateway, "query", candidates)

    assert exc_info.value.chunk_index == 5
    assert exc_info.value.candidate_count == 2
    assert len(provider.calls) == 2  # exhausted the full repair budget, not just one try


@pytest.mark.asyncio
async def test_answer_recovers_from_a_hallucinated_citation_via_repair_retry() -> None:
    """The actual point of the fix: a model that cites an invalid index
    on its first attempt but corrects itself when told the valid range
    must succeed, not fail outright on the first mistake.
    """
    candidates = [_result("only passage"), _result("second passage")]
    provider = FakeProvider(
        [
            {"answer": "Bad first try.", "citations": [{"chunk_index": 9}], "confidence": 0.5},
            {"answer": "Corrected answer.", "citations": [{"chunk_index": 1}], "confidence": 0.9},
        ]
    )
    gateway = Gateway([provider], _router())

    answer, cited = await answer_with_citations(gateway, "query", candidates)

    assert answer.answer == "Corrected answer."
    assert cited[0].content == "second passage"
    assert len(provider.calls) == 2
    # The second call must include the correction turn naming the valid range.
    assert "0 to 1" in provider.calls[1][-1].content


@pytest.mark.asyncio
async def test_answer_with_no_citations_fails_pydantic_validation() -> None:
    """The actual enforcement mechanism from docs/adr/0009: an empty
    citations list fails GroundedAnswer's own schema (min_length=1)
    before answer_with_citations ever runs its own index check.
    """
    with pytest.raises(ValidationError):
        GroundedAnswer(answer="An answer with nothing backing it.", citations=[], confidence=0.9)


@pytest.mark.asyncio
async def test_answer_requires_at_least_one_candidate() -> None:
    gateway = Gateway([FakeProvider([{}])], _router())

    with pytest.raises(ValueError, match="at least one candidate"):
        await answer_with_citations(gateway, "query", [])
