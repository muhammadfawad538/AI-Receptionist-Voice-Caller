"""Citation-grounded answer generation: the actual enforcement mechanism
from docs/adr/0009. `GroundedAnswer.citations` being required
(`min_length=1`) means "no citation" already fails Pydantic validation
and triggers M2's repair-retry. What THIS module adds on top is the one
check Pydantic's static schema can't do on its own: confirming every
cited chunk_index actually corresponds to a real candidate.
"""

from __future__ import annotations

from dispatch.guardrails.injection import wrap_untrusted
from dispatch.llm.gateway import Gateway
from dispatch.llm.prompts import PromptRegistry
from dispatch.llm.router import TaskType
from dispatch.llm.types import Message, Role
from dispatch.rag.schemas import CitationValidationError, GroundedAnswer
from dispatch.rag.search import SearchResult

_registry = PromptRegistry()

# Bounded, same reasoning as M2's Gateway repair-retry: a hallucinated
# citation index is very plausibly a one-off counting mistake the model
# corrects given the exact valid range, not a reason to fail the whole
# call outright on the first occurrence. Small and finite either way.
_MAX_CITATION_REPAIR_ATTEMPTS = 2


def _format_passages(candidates: list[SearchResult]) -> str:
    # Wrapped ONCE around the whole block — see rerank.py's identical
    # reasoning (docs/adr/0015): the numbered [i] citation scheme must
    # stay intact inside the delimiters.
    numbered = "\n\n".join(f"[{i}] {c.content}" for i, c in enumerate(candidates))
    return wrap_untrusted("Retrieved document passages", numbered)


_NO_CUSTOMER_CONTEXT = "(no history on file for this property)"


async def answer_with_citations(
    gateway: Gateway,
    query_text: str,
    candidates: list[SearchResult],
    *,
    customer_context: str | None = None,
) -> tuple[GroundedAnswer, list[SearchResult]]:
    """Returns the grounded answer plus the actual `SearchResult`s it
    cited (resolved from `candidates` by index), so a caller gets real
    chunk/document data to show a user — not just raw indices.

    `customer_context` (M6, docs/adr/0014) is the one place a returning
    customer's prior history (see `memory.customer_memory`) reaches this
    prompt — rendered as explicitly hedged background, never as a
    citable passage or settled fact. Omitted (`None`), the prompt says
    plainly that nothing is on file, which is just as informative to the
    model as a real history would be.

    A hallucinated citation (an index outside `candidates`' range) gets
    one corrective retry — the same philosophy as every other
    structured-output failure in this project (M2's Gateway repair-retry),
    just one layer up: M2's loop validates against a static Pydantic
    schema with no idea how many candidates existed for this call, so
    this specific check has to live here instead. Raises
    `CitationValidationError` only after exhausting the repair attempts.
    """
    if not candidates:
        raise ValueError("answer_with_citations needs at least one candidate")

    messages = [
        Message(
            role=Role.USER,
            content=_registry.get("answer_with_citations", version=3).render(
                query=wrap_untrusted("Customer's spoken question", query_text),
                passages=_format_passages(candidates),
                customer_context=wrap_untrusted(
                    "Property history on file", customer_context or _NO_CUSTOMER_CONTEXT
                ),
            ),
        )
    ]

    last_error: CitationValidationError | None = None
    for _attempt in range(_MAX_CITATION_REPAIR_ATTEMPTS):
        result = await gateway.generate_structured(
            task_type=TaskType.ANSWER_WITH_CITATIONS,
            messages=messages,
            response_model=GroundedAnswer,
        )

        try:
            cited_results = [
                _resolve_citation(citation.chunk_index, candidates)
                for citation in result.data.citations
            ]
        except CitationValidationError as exc:
            last_error = exc
            messages = [
                *messages,
                Message(role=Role.ASSISTANT, content=result.data.model_dump_json()),
                Message(
                    role=Role.USER,
                    content=(
                        f"Your citation chunk_index {exc.chunk_index} does not exist — "
                        f"valid indices are 0 to {exc.candidate_count - 1}. Respond again "
                        "with corrected citations pointing only to passages actually shown above."
                    ),
                ),
            ]
            continue

        return result.data, cited_results

    if last_error is None:  # pragma: no cover - the loop always sets this before falling through
        raise RuntimeError("unreachable: citation repair loop exited with no error recorded")
    raise last_error


def _resolve_citation(chunk_index: int, candidates: list[SearchResult]) -> SearchResult:
    if not 0 <= chunk_index < len(candidates):
        raise CitationValidationError(chunk_index, len(candidates))
    return candidates[chunk_index]
