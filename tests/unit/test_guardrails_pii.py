"""Unit tests for safe_exception_summary — proves the exact gap M5's
staff review found is actually closed: a ValidationError's raw
input_value never reaches the returned summary.
"""

from __future__ import annotations

from pydantic import BaseModel, ValidationError

from dispatch.guardrails.pii import safe_exception_summary


class _Model(BaseModel):
    # customer_question deliberately typed as int here — simulating the
    # exact scenario M5's finding described: a future schema mismatch on
    # THIS specific field (raw caller speech) causing a ValidationError
    # whose own __str__ would otherwise embed the offending value.
    customer_question: int


def test_validation_error_summary_never_includes_the_raw_input_value() -> None:
    raw_caller_speech = "my social security number is 123-45-6789 and I live at 42 Elm Street"

    try:
        _Model.model_validate({"customer_question": raw_caller_speech})
        raise AssertionError("expected a ValidationError")
    except ValidationError as exc:
        # Sanity: prove the raw exception's OWN str() really does embed
        # a chunk of the caller's raw speech — this is the actual bug,
        # not a hypothetical construction. Pydantic truncates the MIDDLE
        # of a long value with "..." but the start/end still leak
        # through, which is exactly why relying on Pydantic's own
        # truncation isn't a fix on its own.
        assert "42 Elm Street" in str(exc)
        summary = safe_exception_summary(exc)

    assert "123-45-6789" not in summary
    assert "42 Elm Street" not in summary
    assert raw_caller_speech not in summary
    assert "ValidationError" in summary
    assert "customer_question" in summary


def test_validation_error_summary_names_the_failing_field_and_error_type() -> None:
    try:
        _Model.model_validate({"customer_question": "not a number at all"})
        raise AssertionError("expected a ValidationError")
    except ValidationError as exc:
        summary = safe_exception_summary(exc)

    assert "customer_question" in summary
    assert "int_parsing" in summary


def test_other_exceptions_get_a_bounded_type_and_message() -> None:
    summary = safe_exception_summary(RuntimeError("something broke"))

    assert summary == "RuntimeError: something broke"


def test_other_exceptions_get_truncated_if_very_long() -> None:
    summary = safe_exception_summary(RuntimeError("x" * 500))

    assert len(summary) < 250
