"""Unit tests for structured-output schemas: the exact validation
boundaries that matter once a real model's output has to pass through them.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from dispatch.llm.schemas import CallIntentClassification


def test_valid_classification_parses() -> None:
    result = CallIntentClassification(intent="emergency", urgency="emergency", confidence=0.95)
    assert result.intent == "emergency"
    assert result.confidence == 0.95


def test_unknown_intent_value_is_rejected() -> None:
    """A model hallucinating a category outside our enum must fail loudly,
    not silently coerce to something else.
    """
    with pytest.raises(ValidationError):
        CallIntentClassification(intent="not_a_real_intent", urgency="normal", confidence=0.5)


@pytest.mark.parametrize("bad_confidence", [-0.1, 1.1])
def test_confidence_out_of_range_is_rejected(bad_confidence: float) -> None:
    with pytest.raises(ValidationError):
        CallIntentClassification(intent="other", urgency="normal", confidence=bad_confidence)


def test_confidence_as_string_is_rejected() -> None:
    """The exact failure mode M2's Step B discussed: a model returning
    confidence as a string ("high") instead of a float.
    """
    with pytest.raises(ValidationError):
        CallIntentClassification(intent="other", urgency="normal", confidence="high")  # type: ignore[arg-type]
