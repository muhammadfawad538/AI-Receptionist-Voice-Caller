"""LLM-based reranking: M2's Gateway scores how relevant each hybrid-search
candidate actually is, then reorders by that score. See docs/adr/0009 for
why this uses an LLM call rather than a dedicated reranker model or
service — free, reuses existing retry/circuit-breaker/fallback infra, at
the cost of being slower and less precise than a purpose-built reranker.
"""

from __future__ import annotations

from dispatch.guardrails.injection import wrap_untrusted
from dispatch.llm.gateway import Gateway
from dispatch.llm.prompts import PromptRegistry
from dispatch.llm.router import TaskType
from dispatch.llm.types import Message, Role
from dispatch.rag.schemas import RerankResult
from dispatch.rag.search import SearchResult

_registry = PromptRegistry()


def _format_passages(candidates: list[SearchResult]) -> str:
    # Wrapped ONCE around the whole block, not per-passage — the numbered
    # [i] citation scheme the prompt and answer_with_citations both rely
    # on has to stay intact inside the delimiters, not be split across
    # several separate wraps (see docs/adr/0015).
    numbered = "\n\n".join(f"[{i}] {c.content}" for i, c in enumerate(candidates))
    return wrap_untrusted("Retrieved document passages", numbered)


async def rerank_candidates(
    gateway: Gateway,
    query_text: str,
    candidates: list[SearchResult],
) -> list[SearchResult]:
    """Returns `candidates` reordered by LLM-judged relevance to
    `query_text`, most relevant first. Empty input returns empty output
    without a call — there's nothing to rank.
    """
    if not candidates:
        return []

    prompt = _registry.get("rerank_chunks", version=3).render(
        query=wrap_untrusted("Customer's spoken question", query_text),
        passages=_format_passages(candidates),
    )

    result = await gateway.generate_structured(
        task_type=TaskType.RERANK_CHUNKS,
        messages=[Message(role=Role.USER, content=prompt)],
        response_model=RerankResult,
    )

    scores_by_index = {s.chunk_index: s.relevance_score for s in result.data.scores}

    # A candidate the model didn't score at all (an omission, not a
    # hallucination) is treated as least relevant, not dropped — a model
    # skipping one entry must not silently exclude a candidate that
    # hybrid search already decided was worth considering.
    def _score_for(index: int) -> float:
        return scores_by_index.get(index, 0.0)

    order = sorted(range(len(candidates)), key=_score_for, reverse=True)
    return [candidates[i] for i in order]
