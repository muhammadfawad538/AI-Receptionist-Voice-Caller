"""Structured-output contracts for the call graph's OWN LLM calls — as
distinct from `dispatch.tools.schemas` (tool call I/O) and
`dispatch.rag.schemas` (M3's RAG-specific LLM outputs). The `quote` node's
SKU selection is a judgment call over a short list of real options, the
same shape as M3's reranking — an LLM call with a strict Pydantic result,
not a hardcoded mapping that doesn't exist in the data.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class SelectedPriceBookItem(BaseModel):
    sku: str
    reasoning: str


class IntakeAssessment(BaseModel):
    """Pairs with `prompts/classify_call_intent/v2.txt` (docs/adr/0022) —
    reuses M2's original `classify_call_intent` prompt family/TaskType,
    which M4 initially deferred in favor of the simpler `is_emergency`
    boolean, now actually wired in as the INTAKE node's real decision.

    `has_enough_info` is the LLM's own judgment; `intake_turns >=
    MAX_INTAKE_TURNS` is the separate, deterministic hard cap the node
    checks regardless of what this says (M9 Step B Q1/Q2) — the two are
    never the same check.
    """

    intent: Literal["general_inquiry", "discovery_call", "support_ticket"]
    has_enough_info: bool
    summary: str
    follow_up_question: str | None = None


class NoMatchingPriceBookItemError(Exception):
    """The model picked a sku that isn't in the candidates it was shown —
    the same class of hallucination M3's citation check guards against,
    caught here because only the quote node knows what candidates existed.
    """

    def __init__(self, sku: str) -> None:
        self.sku = sku
        super().__init__(f"selected sku {sku!r} was not among the candidates shown")
