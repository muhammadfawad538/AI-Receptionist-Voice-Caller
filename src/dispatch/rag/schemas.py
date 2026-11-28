"""Structured-output contracts for reranking and citation-grounded
answers. Both use CHUNK INDEX (position in the candidate list passed to
that call), not database chunk_id — cheaper for the model to produce
correctly than echoing back a UUID, and the caller already has the
candidate list to map indices back to real chunks.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ChunkRelevanceScore(BaseModel):
    chunk_index: int
    relevance_score: float = Field(ge=0.0, le=1.0)


class RerankResult(BaseModel):
    """Pairs with prompts/rerank_chunks/v1.txt."""

    scores: list[ChunkRelevanceScore]


class Citation(BaseModel):
    chunk_index: int


class GroundedAnswer(BaseModel):
    """Pairs with prompts/answer_with_citations/v1.txt.

    `citations` is REQUIRED to be non-empty (`min_length=1`) — this is the
    actual enforcement mechanism from docs/adr/0009: a response with no
    citation fails Pydantic validation and goes through the same
    repair-retry loop as any other structured-output failure (M2). An
    agent cannot produce a grounded answer with nothing grounding it.
    """

    answer: str
    citations: list[Citation] = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)


class CitationValidationError(Exception):
    """A GroundedAnswer cited a chunk_index with no corresponding
    candidate — the model hallucinated a citation to something that was
    never actually retrieved.

    Deliberately NOT caught inside M2's Gateway repair-retry loop: that
    loop validates against a STATIC Pydantic schema, which has no way to
    know how many candidates existed for THIS particular call. This check
    needs the candidate list's actual length, so it happens one layer up,
    in whichever function called generate_structured with that candidate
    list in hand (see rag/answer.py).
    """

    def __init__(self, chunk_index: int, candidate_count: int) -> None:
        self.chunk_index = chunk_index
        self.candidate_count = candidate_count
        super().__init__(
            f"cited chunk_index {chunk_index}, but only {candidate_count} candidates existed"
        )
