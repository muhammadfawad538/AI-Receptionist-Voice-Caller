"""Two distinct resilience mechanisms, deliberately not merged into one:

- `CircuitBreaker`: tracks ONE provider's recent health. After enough
  consecutive failures, it "opens" and says "don't even try this provider"
  for a cooldown window — the thing that stops a struggling provider from
  getting hit by every single call while it's down.
- `build_retrying`: a *single* provider call's retry-with-backoff policy
  (via tenacity), for a transient failure on an otherwise-healthy provider.

The gateway (T4) composes both: check the breaker before attempting a
provider at all; if attempted, retry that one provider via the policy
below; if the provider is breaker-open or retries are exhausted, fall
back to the next provider in the chain.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from enum import StrEnum

from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from dispatch.llm.types import ProviderUnavailableError


class CircuitState(StrEnum):
    CLOSED = "closed"  # normal: every call is attempted
    OPEN = "open"  # too many recent failures: calls are skipped outright
    HALF_OPEN = "half_open"  # cooldown elapsed: let exactly one trial call through


class CircuitBreaker:
    """Per-provider failure tracking. One instance per provider name,
    held by the gateway for the lifetime of the process.
    """

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        recovery_timeout_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._failure_threshold = failure_threshold
        self._recovery_timeout_seconds = recovery_timeout_seconds
        self._clock = clock
        self._state = CircuitState.CLOSED
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        self._half_open_trial_in_flight = False

    @property
    def state(self) -> CircuitState:
        return self._state

    def allow_request(self) -> bool:
        """Call BEFORE attempting a provider. False means "skip this
        provider entirely, go straight to fallback" — the whole point of
        the breaker.
        """
        if self._state == CircuitState.CLOSED:
            return True

        if self._state == CircuitState.OPEN:
            opened_at = self._opened_at
            if opened_at is None:
                # Invariant: record_failure() always sets _opened_at before
                # entering OPEN. If this is somehow reached anyway, fail
                # open (allow the request) rather than raise — a breaker
                # bug should not be able to permanently lock out a
                # provider that might otherwise be healthy.
                return True
            if self._clock() - opened_at >= self._recovery_timeout_seconds:
                self._state = CircuitState.HALF_OPEN
                self._half_open_trial_in_flight = True
                return True  # the one trial call that decides recovery
            return False

        # HALF_OPEN: only the one trial call already in flight is allowed;
        # a simple single-trial gate, sufficient at this project's scale
        # without needing a lock for concurrent trial attempts.
        return not self._half_open_trial_in_flight

    def record_success(self) -> None:
        self._consecutive_failures = 0
        self._state = CircuitState.CLOSED
        self._half_open_trial_in_flight = False
        self._opened_at = None

    def record_failure(self) -> None:
        if self._state == CircuitState.HALF_OPEN:
            # The trial call failed: back to OPEN, cooldown restarts.
            self._half_open_trial_in_flight = False
            self._state = CircuitState.OPEN
            self._opened_at = self._clock()
            return

        self._consecutive_failures += 1
        if self._consecutive_failures >= self._failure_threshold:
            self._state = CircuitState.OPEN
            self._opened_at = self._clock()


def build_retrying(
    *,
    max_attempts: int = 3,
    base_delay_seconds: float = 0.5,
    max_delay_seconds: float = 8.0,
    sleep: Callable[[float], Awaitable[None]] | None = None,
) -> AsyncRetrying:
    """A retry policy for ONE provider's call, not the whole fallback chain.

    Retries only `ProviderUnavailableError` — a transient, provider-side
    failure. A `StructuredOutputValidationError` is a different problem
    (the gateway's repair-retry loop handles that, by amending the prompt,
    not by blindly repeating the same request) and any other exception is
    a bug, not something to retry into silence.

    `wait_exponential_jitter` applies "full jitter" (randomized delay up to
    the exponential ceiling) — the standard defense against many failing
    calls all retrying in lockstep and re-hammering a provider at the exact
    same moment it's trying to recover.

    `sleep` is injectable so tests can run the retry loop's attempt-count
    and exception-handling logic without actually waiting through real
    backoff delays.
    """
    retry = retry_if_exception_type(ProviderUnavailableError)
    stop = stop_after_attempt(max_attempts)
    wait = wait_exponential_jitter(multiplier=base_delay_seconds, max=max_delay_seconds)

    if sleep is not None:
        return AsyncRetrying(retry=retry, stop=stop, wait=wait, reraise=True, sleep=sleep)
    return AsyncRetrying(retry=retry, stop=stop, wait=wait, reraise=True)
