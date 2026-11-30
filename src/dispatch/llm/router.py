"""Model routing: a task type maps to a model TIER, and a tier maps to an
actual model name per provider — never a model name directly. Call sites
(M4's agent nodes) say "this is a `classify_call_intent`-shaped task", not
"use llama-3.3-70b" — see docs/adr/0008 for why that indirection matters
(swapping a model, or reacting to it being deprecated/rate-limited, becomes
a one-line change here instead of a codebase-wide edit).
"""

from __future__ import annotations

from enum import StrEnum


class TaskType(StrEnum):
    """Add one member per distinct kind of structured-output call a module
    makes — not one per prompt version (that's the prompt registry's job).
    """

    CLASSIFY_CALL_INTENT = "classify_call_intent"
    RERANK_CHUNKS = "rerank_chunks"
    ANSWER_WITH_CITATIONS = "answer_with_citations"
    SELECT_PRICE_BOOK_ITEM = "select_price_book_item"
    PHRASE_TURN_RESPONSE = "phrase_turn_response"
    SUMMARIZE_CALL_HISTORY = "summarize_call_history"
    # M8's own eval suite (tests/evals/test_scenario_evals.py) — an
    # LLM-as-judge call is a real structured-output call like any other
    # and belongs in the same routing table, not a special case.
    JUDGE_GROUNDEDNESS = "judge_groundedness"


class ModelTier(StrEnum):
    """Cheap/fast vs. stronger/slower. A task type picks a tier; the tier,
    combined with which provider is currently being tried, picks the
    actual model name.
    """

    FAST = "fast"
    REASONING = "reasoning"


class RoutingError(Exception):
    """The router has no answer for a (task_type, provider) pair — a
    config gap, not a transient failure, so the gateway must not retry or
    fall back on this; it's a bug to fix, not a flaky call to re-attempt.
    """


class Router:
    """Pure lookup, no I/O, no state — easy to construct fresh per test
    with fake tiers/models, and to reconfigure (e.g. from Settings) at
    startup without touching anything else in the gateway.
    """

    def __init__(
        self,
        task_tiers: dict[TaskType, ModelTier],
        provider_models: dict[str, dict[ModelTier, str]],
    ) -> None:
        self._task_tiers = task_tiers
        self._provider_models = provider_models

    def model_for(self, task_type: TaskType, provider_name: str) -> str:
        tier = self._task_tiers.get(task_type)
        if tier is None:
            raise RoutingError(f"no tier configured for task type {task_type!r}")

        models_for_provider = self._provider_models.get(provider_name)
        if models_for_provider is None:
            raise RoutingError(f"no models configured for provider {provider_name!r}")

        model = models_for_provider.get(tier)
        if model is None:
            raise RoutingError(
                f"provider {provider_name!r} has no model configured for tier {tier!r}"
            )
        return model
