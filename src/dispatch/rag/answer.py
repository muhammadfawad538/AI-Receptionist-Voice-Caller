"""Citation-grounded answer generation: the actual enforcement mechanism
from docs/adr/0009. `GroundedAnswer.citations` being required
(`min_length=1`) means "no citation" already fails Pydantic validation
and triggers M2's repair-retry. What THIS module adds on top is the one
check Pydantic's static schema can't do on its own: confirming every
cited chunk_index actually corresponds to a real candidate.
"""

from __future__ import annotations

from dispatch.llm.gateway import Gateway
from dispatch.llm.prompts import PromptRegistry
from dispatch.llm.router import TaskType
from dispatch.llm.types import Message, Role
from dispatch.rag.schemas import CitationValidationError, GroundedAnswer
from dispatch.rag.search import SearchResult

_registry = PromptRegistry()


def _format_passages(candidates: list[SearchResult]) -> str:
    return "\n\n".join(f"[{i}] {c.content}" for i, c in enumerate(candidates))


async def answer_with_citations(
    gateway: Gateway,
    query_text: str,
    candidates: list[SearchResult],
) -> tuple[GroundedAnswer, list[SearchResult]]:
    """Returns the grounded answer plus the actual `SearchResult`s it
    cited (resolved from `candidates` by index), so a caller gets real
    chunk/document data to show a user — not just raw indices.

    Raises `CitationValidationError` if the model cited an index outside
    `candidates`' range — a hallucinated citation, caught here because
    only this function knows how many candidates there actually were.
    """
    if not candidates:
        raise ValueError("answer_with_citations needs at least one candidate")

    prompt = _registry.get("answer_with_citations", version=1).render(
        query=query_text, passages=_format_passages(candidates)
    )

    result = await gateway.generate_structured(
        task_type=TaskType.ANSWER_WITH_CITATIONS,
        messages=[Message(role=Role.USER, content=prompt)],
        response_model=GroundedAnswer,
    )

    cited_results: list[SearchResult] = []
    for citation in result.data.citations:
        if not 0 <= citation.chunk_index < len(candidates):
            raise CitationValidationError(citation.chunk_index, len(candidates))
        cited_results.append(candidates[citation.chunk_index])

    return result.data, cited_results
