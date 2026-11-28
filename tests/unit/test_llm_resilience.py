"""Unit tests for the circuit breaker and retry policy — both run with a
fake clock / instant sleep, so this file exercises real timing LOGIC
without a single real wait.
"""

from __future__ import annotations

import pytest

from dispatch.llm.resilience import CircuitBreaker, CircuitState, build_retrying
from dispatch.llm.types import ProviderUnavailableError


class FakeClock:
    """A controllable clock: advances only when the test tells it to."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_circuit_stays_closed_below_the_failure_threshold() -> None:
    breaker = CircuitBreaker(failure_threshold=3, clock=FakeClock())
    breaker.record_failure()
    breaker.record_failure()
    assert breaker.state == CircuitState.CLOSED
    assert breaker.allow_request() is True


def test_circuit_opens_at_the_failure_threshold_and_blocks_requests() -> None:
    breaker = CircuitBreaker(failure_threshold=3, clock=FakeClock())
    for _ in range(3):
        breaker.record_failure()

    assert breaker.state == CircuitState.OPEN
    assert breaker.allow_request() is False


def test_circuit_moves_to_half_open_after_cooldown_and_allows_one_trial() -> None:
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout_seconds=30.0, clock=clock)
    breaker.record_failure()
    assert breaker.allow_request() is False  # still within cooldown

    clock.advance(31.0)
    assert breaker.allow_request() is True  # cooldown elapsed: one trial allowed
    assert breaker.state == CircuitState.HALF_OPEN


def test_half_open_trial_success_closes_the_circuit() -> None:
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout_seconds=30.0, clock=clock)
    breaker.record_failure()
    clock.advance(31.0)
    breaker.allow_request()  # enters HALF_OPEN

    breaker.record_success()

    assert breaker.state == CircuitState.CLOSED
    assert breaker.allow_request() is True


def test_half_open_trial_failure_reopens_and_restarts_cooldown() -> None:
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout_seconds=30.0, clock=clock)
    breaker.record_failure()
    clock.advance(31.0)
    breaker.allow_request()  # enters HALF_OPEN

    breaker.record_failure()  # the trial call itself failed

    assert breaker.state == CircuitState.OPEN
    assert breaker.allow_request() is False  # cooldown restarted, not elapsed again yet
    clock.advance(31.0)
    assert breaker.allow_request() is True  # new cooldown elapsed


async def _instant_sleep(_seconds: float) -> None:
    """Replaces tenacity's real sleep so backoff delays don't slow tests."""


@pytest.mark.asyncio
async def test_retry_succeeds_after_transient_failures_within_budget() -> None:
    attempts = {"count": 0}

    async def flaky_call() -> str:
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise ProviderUnavailableError("fake", "temporary glitch")
        return "ok"

    retrying = build_retrying(max_attempts=5, sleep=_instant_sleep)
    result = None
    async for attempt in retrying:
        with attempt:
            result = await flaky_call()

    assert result == "ok"
    assert attempts["count"] == 3


@pytest.mark.asyncio
async def test_retry_gives_up_after_max_attempts_and_reraises() -> None:
    attempts = {"count": 0}

    async def always_fails() -> str:
        attempts["count"] += 1
        raise ProviderUnavailableError("fake", "still down")

    retrying = build_retrying(max_attempts=3, sleep=_instant_sleep)

    with pytest.raises(ProviderUnavailableError):
        async for attempt in retrying:
            with attempt:
                await always_fails()

    assert attempts["count"] == 3


@pytest.mark.asyncio
async def test_retry_does_not_retry_a_different_exception_type() -> None:
    """Only ProviderUnavailableError is retried — a bug-class exception
    (ValueError here, standing in for "not what this policy is for")
    must propagate on the first attempt, not get silently retried.
    """
    attempts = {"count": 0}

    async def raises_value_error() -> None:
        attempts["count"] += 1
        raise ValueError("not a transient provider failure")

    retrying = build_retrying(max_attempts=5, sleep=_instant_sleep)

    with pytest.raises(ValueError, match="not a transient provider failure"):
        async for attempt in retrying:
            with attempt:
                await raises_value_error()

    assert attempts["count"] == 1
