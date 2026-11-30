"""Closes the exact PII-logging gap M5's staff review found:
`logger.exception()`'s automatic formatting (the exception's own
`str()`) is NOT covered by `observability.logging`'s `_FORBIDDEN_KEYS`
guard — that guard only inspects `extra={}` KEYS, and never sees this
path at all. See docs/adr/0015.

Scoped to the SPECIFIC, identified mechanism: `pydantic.ValidationError`
embeds the raw offending value (`input_value=...`) directly in its own
`str()`, and `customer_question` (raw caller speech) is the one field in
this codebase that could realistically end up there if a future schema
mismatch occurred on it. Most other custom exception types in this
project (`SkuNotFoundError`, `SlotAlreadyBookedError`,
`CitationValidationError`, etc.) were deliberately designed with
non-PII-bearing messages from the start — this module doesn't try to
solve every hypothetical future leak, only the one actually found.

ONE NAMED EXCEPTION to that "non-PII-bearing by design" claim:
`llm.types.LLMError` and its subclasses (`ProviderUnavailableError`,
etc.) are explicitly documented, by their OWN class docstring, to embed
a raw provider HTTP response body — a DIFFERENT, already-accepted M2
decision ("that's fine for logs"), not something this function
re-examines or newly covers. Calling `safe_exception_summary` on one of
those falls through to the generic `type(exc).__name__: str(exc)[:200]`
branch below, which still carries that pre-existing, provider-authored
(not caller-authored) content — consistent with M2's own decision, not
a gap this fix leaves open.
"""

from __future__ import annotations

from pydantic import ValidationError

_MAX_SAFE_MESSAGE_CHARS = 200


def safe_exception_summary(exc: BaseException) -> str:
    """A log-safe summary of `exc` — never the raw value a
    `ValidationError` embeds in its own message. Pydantic's structured
    error list (`loc`/`type`) describes WHERE and WHAT KIND of failure
    occurred without ever including the actual offending value, so it's
    safe to log in full; the exception's own `__str__` (which DOES
    include `input_value`) is deliberately never used here.
    """
    if isinstance(exc, ValidationError):
        fields = ", ".join(
            f"{'.'.join(str(p) for p in error['loc'])} ({error['type']})" for error in exc.errors()
        )
        return f"ValidationError: {fields}"

    return f"{type(exc).__name__}: {str(exc)[:_MAX_SAFE_MESSAGE_CHARS]}"
