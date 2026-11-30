"""The Gateway: the one thing call sites talk to. Composes, as distinct
layers (see docs/adr/0008):

  router -> picks the model for (task_type, provider)
  per-provider retry (tenacity, resilience.py) -> survives a single
      transient blip on an otherwise-healthy provider
  circuit breaker (resilience.py) -> skips a provider outright once it's
      failed enough to be worth giving a cooldown, rather than retrying
      a provider that's genuinely down
  fallback chain -> if one provider's retries are exhausted (or its
      breaker is open), try the next provider, in order
  repair-retry -> if a provider's MODEL responds but the output doesn't
      validate, feed the exact validation error back as a correction,
      bounded by max_repair_attempts, before giving up on that provider
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable

from langfuse import Langfuse
from pydantic import BaseModel
from tenacity import AsyncRetrying

from dispatch.llm.protocol import LLMProvider, StreamingLLMProvider
from dispatch.llm.resilience import CircuitBreaker, build_retrying
from dispatch.llm.router import Router, TaskType
from dispatch.llm.types import (
    AllProvidersExhaustedError,
    Message,
    ProviderUnavailableError,
    Role,
    StructuredGenerationResult,
    StructuredOutputError,
    StructuredOutputValidationError,
)
from dispatch.observability.tracing import traced_span

# Caps how much of a malformed response gets echoed back into the repair
# conversation. A model that malfunctions by producing a very large or
# repetitive blob is a real (not hypothetical) failure mode — without a
# cap, that blob would be re-sent as an assistant turn on every repair
# attempt, compounding token cost each time rather than just failing once.
_MAX_RAW_RESPONSE_CHARS_IN_REPAIR_PROMPT = 2000


class Gateway:
    def __init__(
        self,
        providers: list[LLMProvider],
        router: Router,
        *,
        max_repair_attempts: int = 2,
        retrying_factory: Callable[[], AsyncRetrying] = build_retrying,
        circuit_breaker_factory: Callable[[], CircuitBreaker] = CircuitBreaker,
        tracer: Langfuse | None = None,
    ) -> None:
        if not providers:
            raise ValueError("Gateway needs at least one provider")
        self._providers = providers
        self._router = router
        self._max_repair_attempts = max_repair_attempts
        self._retrying_factory = retrying_factory
        self._tracer = tracer
        # One breaker per provider, keyed by name — a provider's recent
        # health is tracked across every call through this gateway
        # instance, not reset each time.
        self._breakers: dict[str, CircuitBreaker] = {
            provider.name: circuit_breaker_factory() for provider in providers
        }

    @property
    def tracer(self) -> Langfuse | None:
        """Exposed so other code (the call graph) can create its own
        spans that correctly nest under the SAME trace as this Gateway's
        own LLM-call spans — OTel's context propagation groups them
        together automatically as long as the same client is used.
        """
        return self._tracer

    async def generate_structured[T: BaseModel](
        self,
        *,
        task_type: TaskType,
        messages: list[Message],
        response_model: type[T],
        max_tokens: int | None = None,
    ) -> StructuredGenerationResult[T]:
        provider_errors: dict[str, str] = {}

        for provider in self._providers:
            breaker = self._breakers[provider.name]
            if not breaker.allow_request():
                provider_errors[provider.name] = "circuit open: skipped without attempting"
                continue

            model = self._router.model_for(task_type, provider.name)
            try:
                result = await self._call_with_repair_retry(
                    provider,
                    messages,
                    response_model,
                    model,
                    max_tokens=max_tokens,
                    task_type=task_type,
                )
            except ProviderUnavailableError as exc:
                # Transient and this provider's own retries (tenacity) are
                # already exhausted — this is a real strike against it.
                breaker.record_failure()
                provider_errors[provider.name] = str(exc)
                continue
            except StructuredOutputError as exc:
                # The MODEL couldn't comply even after repair attempts —
                # a quality problem, not "this provider is down". Falls
                # back to the next provider (a different model entirely
                # might succeed), but does NOT count against the breaker.
                provider_errors[provider.name] = str(exc)
                continue

            breaker.record_success()
            return result

        raise AllProvidersExhaustedError(provider_errors)

    async def generate_stream(
        self,
        *,
        task_type: TaskType,
        messages: list[Message],
    ) -> AsyncIterator[str]:
        """Yields text deltas from the first streaming-capable, circuit-closed
        provider. Falls back to the next provider ONLY if a provider fails
        before its first chunk — once anything has been yielded, a failure
        propagates instead of silently switching providers, because a
        caller who already produced partial output (e.g. spoke half a
        sentence) can't have that un-said. See `StreamingLLMProvider`.
        """
        provider_errors: dict[str, str] = {}

        for provider in self._providers:
            if not isinstance(provider, StreamingLLMProvider):
                continue

            breaker = self._breakers[provider.name]
            if not breaker.allow_request():
                provider_errors[provider.name] = "circuit open: skipped without attempting"
                continue

            model = self._router.model_for(task_type, provider.name)
            stream = provider.generate_stream(messages=messages, model=model)

            try:
                first_chunk = await anext(stream)
            except StopAsyncIteration:
                breaker.record_success()
                return
            except ProviderUnavailableError as exc:
                breaker.record_failure()
                provider_errors[provider.name] = str(exc)
                continue

            breaker.record_success()
            yield first_chunk
            try:
                async for chunk in stream:
                    yield chunk
            except ProviderUnavailableError:
                breaker.record_failure()
                raise
            # Deliberately NOT caught here: GeneratorExit/CancelledError
            # from a caller abandoning this generator mid-stream (e.g. a
            # caller-initiated barge-in — see docs/adr/0013). Recording
            # neither success nor failure on the breaker in that case is
            # the correct call, not a gap: a caller choosing to interrupt
            # the agent says nothing about whether THIS provider is
            # healthy, so penalizing it would be wrong.
            return

        raise AllProvidersExhaustedError(provider_errors)

    async def _call_with_repair_retry[T: BaseModel](
        self,
        provider: LLMProvider,
        messages: list[Message],
        response_model: type[T],
        model: str,
        *,
        max_tokens: int | None,
        task_type: TaskType,
    ) -> StructuredGenerationResult[T]:
        attempt_messages = list(messages)
        last_validation_error = ""

        for _repair_attempt in range(self._max_repair_attempts):
            result: StructuredGenerationResult[T] | None = None
            retrying = self._retrying_factory()
            try:
                # Tenacity retries ONLY ProviderUnavailableError here (see
                # resilience.build_retrying) — a transient blip on THIS
                # provider/model. If its own attempt budget is exhausted,
                # the exception propagates past this try/except (it's not
                # StructuredOutputValidationError) to the caller, which
                # falls back to the next provider.
                async for attempt in retrying:
                    with attempt:
                        # Metadata only — provider/model/token counts,
                        # NEVER the actual message/output content. Those
                        # carry caller speech and untrusted document
                        # content this project has been deliberately
                        # careful about since M7; sending it to a
                        # third-party tracing service is a data-sharing
                        # decision this ADR does not make (docs/adr/0016).
                        async with traced_span(
                            self._tracer,
                            f"llm.{task_type.value}",
                            as_type="generation",
                            model=model,
                            metadata={"provider": provider.name},
                        ) as span:
                            result = await provider.generate_structured(
                                messages=attempt_messages,
                                response_model=response_model,
                                model=model,
                                max_tokens=max_tokens,
                            )
                            if span is not None and result.usage is not None:
                                span.update(
                                    usage_details={
                                        k: v
                                        for k, v in {
                                            "input": result.usage.prompt_tokens,
                                            "output": result.usage.completion_tokens,
                                        }.items()
                                        if v is not None
                                    }
                                )
            except StructuredOutputValidationError as exc:
                last_validation_error = exc.validation_error
                truncated_response = exc.raw_response[:_MAX_RAW_RESPONSE_CHARS_IN_REPAIR_PROMPT]
                attempt_messages = [
                    *attempt_messages,
                    Message(role=Role.ASSISTANT, content=truncated_response),
                    Message(
                        role=Role.USER,
                        content=(
                            "Your previous response did not match the required schema: "
                            f"{exc.validation_error}. Respond again with ONLY corrected JSON "
                            "matching the required shape."
                        ),
                    ),
                ]
                continue

            if result is not None:
                return result

        raise StructuredOutputError(
            attempts=self._max_repair_attempts, last_error=last_validation_error
        )
