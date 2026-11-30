"""Unit tests for the Gateway: routing, per-provider retry, circuit
breaker, fallback across providers, and the repair-retry loop — all
exercised with fake providers (no real network, no real backoff delay).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import pytest
from langfuse import Langfuse
from pydantic import BaseModel
from tenacity import AsyncRetrying

from dispatch.llm.gateway import _MAX_RAW_RESPONSE_CHARS_IN_REPAIR_PROMPT, Gateway
from dispatch.llm.resilience import CircuitBreaker, CircuitState, build_retrying
from dispatch.llm.router import ModelTier, Router, RoutingError, TaskType
from dispatch.llm.types import (
    AllProvidersExhaustedError,
    GenerationUsage,
    Message,
    ProviderUnavailableError,
    Role,
    StructuredGenerationResult,
    StructuredOutputValidationError,
)


class _Result(BaseModel):
    value: str


class FakeProvider:
    """Replays a scripted sequence of outcomes, one per call. Records
    every call's messages and model so tests can assert on them — this
    is what proves the repair-retry loop actually amends the conversation,
    not just that it eventually returns something.
    """

    def __init__(self, name: str, outcomes: Sequence[Exception | dict[str, object]]) -> None:
        self.name = name
        self._outcomes = list(outcomes)
        self.calls: list[tuple[list[Message], str]] = []

    async def generate_structured(
        self,
        *,
        messages: list[Message],
        response_model: type[_Result],
        model: str,
        max_tokens: int | None = None,
    ) -> StructuredGenerationResult[_Result]:
        self.calls.append((messages, model))
        if not self._outcomes:
            raise AssertionError(f"{self.name} called more times than scripted")
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return StructuredGenerationResult(
            data=response_model.model_validate(outcome),
            provider=self.name,
            model=model,
            usage=GenerationUsage(total_tokens=10),
        )


def _router() -> Router:
    return Router(
        task_tiers={TaskType.CLASSIFY_CALL_INTENT: ModelTier.FAST},
        provider_models={
            "primary": {ModelTier.FAST: "primary-fast-model"},
            "secondary": {ModelTier.FAST: "secondary-fast-model"},
        },
    )


async def _instant_sleep(_seconds: float) -> None:
    pass


def _no_delay() -> Callable[[], AsyncRetrying]:
    """A retrying-factory with no real sleep — keeps these tests instant."""
    return lambda: build_retrying(max_attempts=2, sleep=_instant_sleep)


MESSAGES = [Message(role=Role.USER, content="hello")]


@pytest.mark.asyncio
async def test_first_provider_success_returns_immediately() -> None:
    primary = FakeProvider("primary", [{"value": "ok"}])
    secondary = FakeProvider("secondary", [])
    gateway = Gateway([primary, secondary], _router(), retrying_factory=_no_delay())

    result = await gateway.generate_structured(
        task_type=TaskType.CLASSIFY_CALL_INTENT, messages=MESSAGES, response_model=_Result
    )

    assert result.data.value == "ok"
    assert result.provider == "primary"
    assert len(secondary.calls) == 0  # fallback never needed


@pytest.mark.asyncio
async def test_router_picks_the_right_model_per_provider() -> None:
    primary = FakeProvider("primary", [{"value": "ok"}])
    gateway = Gateway([primary], _router(), retrying_factory=_no_delay())

    await gateway.generate_structured(
        task_type=TaskType.CLASSIFY_CALL_INTENT, messages=MESSAGES, response_model=_Result
    )

    _, model_used = primary.calls[0]
    assert model_used == "primary-fast-model"


@pytest.mark.asyncio
async def test_falls_back_to_next_provider_when_first_is_unavailable() -> None:
    primary = FakeProvider(
        "primary",
        [ProviderUnavailableError("primary", "down"), ProviderUnavailableError("primary", "down")],
    )
    secondary = FakeProvider("secondary", [{"value": "ok"}])
    gateway = Gateway([primary, secondary], _router(), retrying_factory=_no_delay())

    result = await gateway.generate_structured(
        task_type=TaskType.CLASSIFY_CALL_INTENT, messages=MESSAGES, response_model=_Result
    )

    assert result.provider == "secondary"


@pytest.mark.asyncio
async def test_all_providers_exhausted_raises_with_both_errors() -> None:
    primary = FakeProvider("primary", [ProviderUnavailableError("primary", "down")] * 2)
    secondary = FakeProvider("secondary", [ProviderUnavailableError("secondary", "also down")] * 2)
    gateway = Gateway([primary, secondary], _router(), retrying_factory=_no_delay())

    with pytest.raises(AllProvidersExhaustedError) as exc_info:
        await gateway.generate_structured(
            task_type=TaskType.CLASSIFY_CALL_INTENT, messages=MESSAGES, response_model=_Result
        )

    assert "primary" in exc_info.value.provider_errors
    assert "secondary" in exc_info.value.provider_errors


@pytest.mark.asyncio
async def test_repair_retry_succeeds_within_budget_without_falling_back() -> None:
    """First response fails schema validation; the gateway must send a
    correction and succeed on the SAME provider — not jump to fallback
    for what is a model-output problem, not a provider-down problem.
    """
    primary = FakeProvider(
        "primary",
        [
            StructuredOutputValidationError("not json", "invalid JSON"),
            {"value": "corrected"},
        ],
    )
    secondary = FakeProvider("secondary", [])
    gateway = Gateway(
        [primary, secondary],
        _router(),
        max_repair_attempts=2,
        retrying_factory=_no_delay(),
    )

    result = await gateway.generate_structured(
        task_type=TaskType.CLASSIFY_CALL_INTENT, messages=MESSAGES, response_model=_Result
    )

    assert result.data.value == "corrected"
    assert result.provider == "primary"
    assert len(secondary.calls) == 0

    # The second call must include the correction turn, not just the
    # original messages replayed unchanged.
    second_call_messages, _ = primary.calls[1]
    assert len(second_call_messages) > len(MESSAGES)
    assert "invalid JSON" in second_call_messages[-1].content


@pytest.mark.asyncio
async def test_repair_retry_caps_raw_response_echoed_back_into_conversation() -> None:
    """A model malfunctioning by returning a huge/repetitive blob must not
    get that blob fully re-sent on the next repair attempt — found via
    review: this was previously uncapped, compounding token cost per
    repair attempt on a pathological response.
    """
    huge_blob = "x" * (_MAX_RAW_RESPONSE_CHARS_IN_REPAIR_PROMPT * 5)
    primary = FakeProvider(
        "primary",
        [
            StructuredOutputValidationError(huge_blob, "invalid JSON"),
            {"value": "corrected"},
        ],
    )
    gateway = Gateway([primary], _router(), max_repair_attempts=2, retrying_factory=_no_delay())

    await gateway.generate_structured(
        task_type=TaskType.CLASSIFY_CALL_INTENT, messages=MESSAGES, response_model=_Result
    )

    second_call_messages, _ = primary.calls[1]
    echoed_message = next(m for m in second_call_messages if m.role == Role.ASSISTANT)
    assert len(echoed_message.content) <= _MAX_RAW_RESPONSE_CHARS_IN_REPAIR_PROMPT


@pytest.mark.asyncio
async def test_repair_retry_exhausted_falls_back_to_next_provider() -> None:
    primary = FakeProvider(
        "primary",
        [
            StructuredOutputValidationError("bad1", "err1"),
            StructuredOutputValidationError("bad2", "err2"),
        ],
    )
    secondary = FakeProvider("secondary", [{"value": "ok"}])
    gateway = Gateway(
        [primary, secondary],
        _router(),
        max_repair_attempts=2,
        retrying_factory=_no_delay(),
    )

    result = await gateway.generate_structured(
        task_type=TaskType.CLASSIFY_CALL_INTENT, messages=MESSAGES, response_model=_Result
    )

    assert result.provider == "secondary"


@pytest.mark.asyncio
async def test_structured_output_failure_does_not_count_against_circuit_breaker() -> None:
    """A model-quality failure must not be treated the same as the
    provider being down — the breaker should stay closed.
    """
    primary = FakeProvider("primary", [StructuredOutputValidationError("bad", "err")] * 2)
    secondary = FakeProvider("secondary", [{"value": "ok"}])
    primary_breaker = CircuitBreaker(failure_threshold=1)
    secondary_breaker = CircuitBreaker(failure_threshold=1)
    breakers_in_construction_order = iter([primary_breaker, secondary_breaker])
    gateway = Gateway(
        [primary, secondary],
        _router(),
        max_repair_attempts=2,
        retrying_factory=_no_delay(),
        circuit_breaker_factory=lambda: next(breakers_in_construction_order),
    )

    await gateway.generate_structured(
        task_type=TaskType.CLASSIFY_CALL_INTENT, messages=MESSAGES, response_model=_Result
    )

    assert primary_breaker.state == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_circuit_breaker_skips_provider_without_attempting_once_open() -> None:
    primary = FakeProvider(
        "primary",
        [ProviderUnavailableError("primary", "down")] * 10,  # more than enough to open + 1 more
    )
    secondary = FakeProvider("secondary", [{"value": "first"}, {"value": "second"}])
    # Each provider needs its OWN breaker instance — the factory is called
    # once per provider at construction, so a single shared lambda would
    # make opening primary's breaker also "open" secondary's (the exact
    # bug this test caught on the first attempt at writing it).
    breakers_in_construction_order = iter(
        [CircuitBreaker(failure_threshold=1), CircuitBreaker(failure_threshold=1)]
    )
    gateway = Gateway(
        [primary, secondary],
        _router(),
        retrying_factory=_no_delay(),
        circuit_breaker_factory=lambda: next(breakers_in_construction_order),
    )

    # First call: primary attempted, fails, breaker opens; falls back to secondary.
    await gateway.generate_structured(
        task_type=TaskType.CLASSIFY_CALL_INTENT, messages=MESSAGES, response_model=_Result
    )
    calls_after_first = len(primary.calls)

    # Second call: breaker is open, primary must NOT be attempted at all.
    await gateway.generate_structured(
        task_type=TaskType.CLASSIFY_CALL_INTENT, messages=MESSAGES, response_model=_Result
    )

    assert len(primary.calls) == calls_after_first  # no new attempt on primary


@pytest.mark.asyncio
async def test_unknown_task_type_routing_error_propagates() -> None:
    router = Router(task_tiers={}, provider_models={})
    primary = FakeProvider("primary", [])
    gateway = Gateway([primary], router, retrying_factory=_no_delay())

    with pytest.raises(RoutingError):
        await gateway.generate_structured(
            task_type=TaskType.CLASSIFY_CALL_INTENT, messages=MESSAGES, response_model=_Result
        )


def test_gateway_requires_at_least_one_provider() -> None:
    with pytest.raises(ValueError, match="at least one provider"):
        Gateway([], _router())


@pytest.mark.asyncio
async def test_a_configured_tracer_does_not_change_the_actual_result() -> None:
    """M8's tracing wiring (docs/adr/0016) must be purely observational
    — a real (fake-credentialed) tracer configured on the Gateway must
    not change what generate_structured actually returns.
    """
    primary = FakeProvider("primary", [{"value": "ok"}])
    tracer = Langfuse(public_key="pk-fake", secret_key="sk-fake", host="https://cloud.langfuse.com")  # noqa: S106
    try:
        gateway = Gateway([primary], _router(), retrying_factory=_no_delay(), tracer=tracer)

        result = await gateway.generate_structured(
            task_type=TaskType.CLASSIFY_CALL_INTENT, messages=MESSAGES, response_model=_Result
        )

        assert result.data.value == "ok"
        assert result.provider == "primary"
    finally:
        tracer.shutdown()
