"""Shared types for the LLM gateway: messages, usage, results, and the
exception hierarchy every provider adapter and the gateway itself use.

The exception hierarchy encodes the one decision that matters most here:
a FAILED call is either (a) transient/provider-side — worth a retry or a
fallback to another provider — or (b) the model's output didn't validate
against our schema, which is a different problem with a different fix
(ask the model to correct itself, not just try again blindly). Mixing
these into one generic exception would make the gateway's retry logic
unable to tell them apart.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class Role(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


class Message(BaseModel):
    """One turn in the conversation sent to a provider."""

    model_config = ConfigDict(frozen=True)

    role: Role
    content: str


class GenerationUsage(BaseModel):
    """Token accounting. All optional: not every provider reports every
    field the same way, and a missing usage report must not crash a call
    that otherwise succeeded — it just means cost tracking (M8) has a gap
    for that one call, which is itself something worth being able to see.
    """

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None


class StructuredGenerationResult[SchemaT: BaseModel](BaseModel):
    """What a successful call returns: the validated data, plus enough
    metadata to log, trace, and bill it (M8) without re-deriving anything.
    """

    data: SchemaT
    provider: str
    model: str
    usage: GenerationUsage | None = None
    attempts: int = 1


class LLMError(Exception):
    """Base for every error this module raises. Catching this (not a bare
    `Exception`) at a call site means "something about talking to an LLM
    went wrong", distinct from a bug in the caller's own code.

    SECURITY NOTE for every subclass below: messages here can embed a raw
    provider HTTP response body (see providers/_http.py, up to 500 chars)
    or a raw model response. That's fine for logs — it's exactly the
    detail you want server-side — but `str(exc)` must NEVER be returned
    directly to an external API caller once this gateway sits behind an
    endpoint (M4+). Use the same pattern as `api/errors.py`: log the full
    exception, return a fixed generic message.
    """


class ProviderUnavailableError(LLMError):
    """Transient and provider-side: a timeout, a 429, a 5xx. The gateway's
    retry/backoff and fallback-to-next-provider logic responds to this —
    the caller never sees it directly unless every provider in the chain
    is exhausted.
    """

    def __init__(self, provider: str, message: str) -> None:
        self.provider = provider
        super().__init__(f"{provider}: {message}")


class StructuredOutputValidationError(LLMError):
    """The model responded, but its output didn't validate against the
    requested schema. Raised BY a provider adapter after it tries to parse
    the response — carries the raw text and the Pydantic error so the
    gateway's repair-retry loop can quote the exact problem back to the
    model, which works far better than a generic "try again".
    """

    def __init__(self, raw_response: str, validation_error: str) -> None:
        self.raw_response = raw_response
        self.validation_error = validation_error
        super().__init__(f"response failed schema validation: {validation_error}")


class StructuredOutputError(LLMError):
    """Raised BY the gateway when the repair-retry budget is exhausted and
    the model still hasn't produced valid output. Distinct from
    StructuredOutputValidationError (which is one failed attempt) — this
    is "we gave up", a decision only the gateway (which owns the retry
    budget) can make.
    """

    def __init__(self, attempts: int, last_error: str) -> None:
        self.attempts = attempts
        self.last_error = last_error
        super().__init__(f"gave up after {attempts} attempt(s): {last_error}")


class AllProvidersExhaustedError(LLMError):
    """Every provider in the fallback chain failed for this call."""

    def __init__(self, provider_errors: dict[str, str]) -> None:
        self.provider_errors = provider_errors
        detail = "; ".join(f"{p}: {e}" for p, e in provider_errors.items())
        super().__init__(f"all providers failed: {detail}")
