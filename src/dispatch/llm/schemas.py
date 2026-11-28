"""Structured-output contracts: the Pydantic schemas call sites ask the
gateway to fill in. Each one pairs with a specific prompt in `prompts/`
(the prompt's own text describes the exact shape the model must return,
so the two are versioned and reviewed together).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class CallIntentClassification(BaseModel):
    """Pairs with prompts/classify_call_intent/v1.txt. This is the first
    real decision point in M4's call graph: route to the emergency path,
    a normal diagnosis flow, a reschedule flow, or a billing hand-off.
    """

    intent: Literal[
        "new_service_request", "emergency", "schedule_change", "billing_question", "other"
    ]
    urgency: Literal["emergency", "normal"]
    confidence: float = Field(ge=0.0, le=1.0)
