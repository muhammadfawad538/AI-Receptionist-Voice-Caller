"""Structured-output contract for M6's one new LLM call (rolling
summarization) — parallel to `agents.schemas`, `rag.schemas`,
`tools.schemas` for their own modules.
"""

from __future__ import annotations

from pydantic import BaseModel


class CallSummary(BaseModel):
    summary: str
