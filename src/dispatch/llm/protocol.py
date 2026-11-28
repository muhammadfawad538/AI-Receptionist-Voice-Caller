"""The provider contract. A `Protocol`, not a base class: any object with
this shape satisfies it, so a provider adapter needs no inheritance and no
dependency on this module at runtime — just the right async method. This is
what lets the gateway hold a plain `list[LLMProvider]` without caring what
concrete classes are in it.
"""

from __future__ import annotations

from typing import Protocol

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
