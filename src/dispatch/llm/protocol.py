"""The provider contract. A `Protocol`, not a base class: any object with
this shape satisfies it, so a provider adapter needs no inheritance and no
dependency on this module at runtime — just the right async method. This is
what lets the gateway hold a plain `list[LLMProvider]` without caring what
concrete classes are in it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from pydantic import BaseModel

from dispatch.llm.types import Message, StructuredGenerationResult


class LLMProvider(Protocol):
    """One provider's ability to generate structured output.

    Contract a conforming adapter MUST follow:
    - Transient failure (timeout, 429, 5xx) -> raise `ProviderUnavailableError`.
    - Model responded but output failed schema validation ->
      raise `StructuredOutputValidationError` (carrying the raw text and
      the validation error) — NOT a generic exception, and NOT a silent
      best-effort return of invalid data.
    - Success -> return a fully validated `StructuredGenerationResult`.
    The gateway (not the adapter) owns retry/backoff, the repair-retry
    loop, and fallback across providers — an adapter only ever makes one
    attempt per call.
    """

    name: str

    async def generate_structured[T: BaseModel](
        self,
        *,
        messages: list[Message],
        response_model: type[T],
        model: str,
        max_tokens: int | None = None,
    ) -> StructuredGenerationResult[T]: ...


@runtime_checkable
class StreamingLLMProvider(Protocol):
    """A NARROWER capability than `LLMProvider` — M5's one new need (plain
    text, streamed as it's generated, for turn phrasing) deliberately
    isn't folded into `LLMProvider` itself. There's no schema to validate
    against a text stream, and critically no mid-stream fallback is
    possible (a caller who already heard half a sentence can't have it
    un-said by silently switching providers) — a different enough
    contract that forcing every provider to implement it now would be
    exactly the kind of speculative abstraction docs/adr/0008 already
    chose not to build ahead of need. `@runtime_checkable` lets the
    gateway check `isinstance(provider, StreamingLLMProvider)` to find
    which configured providers actually support this, rather than every
    provider being required to.

    Same failure contract as `LLMProvider.generate_structured` for
    anything BEFORE the first chunk is yielded (raise
    `ProviderUnavailableError`); a failure AFTER the first chunk still
    raises it, but the caller has already produced partial output it
    cannot retract — an inherent property of streaming, not something
    this contract can paper over.
    """

    name: str

    def generate_stream(
        self,
        *,
        messages: list[Message],
        model: str,
        max_tokens: int | None = None,
    ) -> AsyncIterator[str]: ...
