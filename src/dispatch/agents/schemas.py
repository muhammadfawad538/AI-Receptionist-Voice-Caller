"""Structured-output contracts for the call graph's OWN LLM calls — as
distinct from `dispatch.tools.schemas` (tool call I/O) and
`dispatch.rag.schemas` (M3's RAG-specific LLM outputs). The `quote` node's
SKU selection is a judgment call over a short list of real options, the
same shape as M3's reranking — an LLM call with a strict Pydantic result,
not a hardcoded mapping that doesn't exist in the data.
"""

from __future__ import annotations

from pydantic import BaseModel


class SelectedPriceBookItem(BaseModel):
    sku: str
    reasoning: str


class NoMatchingPriceBookItemError(Exception):
    """The model picked a sku that isn't in the candidates it was shown —
    the same class of hallucination M3's citation check guards against,
    caught here because only the quote node knows what candidates existed.
    """

    def __init__(self, sku: str) -> None:
        self.sku = sku
        super().__init__(f"selected sku {sku!r} was not among the candidates shown")
