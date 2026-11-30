"""The groundedness judge for T3's scenario evals (docs/adr/0016).

Lives in tests/evals/, not src/dispatch/, because nothing in production
calls this — it's purely an offline eval concern, same reasoning as the
project's src/ vs tests/ split everywhere else. Its PROMPT is still a
versioned file (not an inline string), same discipline CLAUDE.md requires
of every prompt — just rooted under tests/evals/prompts/ instead of
src/dispatch/llm/prompts/, via its own PromptRegistry instance.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from dispatch.guardrails.injection import wrap_untrusted
from dispatch.llm.gateway import Gateway
from dispatch.llm.prompts import PromptRegistry
from dispatch.llm.router import TaskType
from dispatch.llm.types import Message, Role

_registry = PromptRegistry(prompts_dir=Path(__file__).resolve().parent / "prompts")


class GroundednessJudgment(BaseModel):
    is_grounded: bool
    reasoning: str


async def judge_groundedness(
    gateway: Gateway, *, reference: str, diagnosis: str
) -> GroundednessJudgment:
    """Asks an LLM judge whether `diagnosis` (the graph's own
    `CallState.diagnosis_summary`) is actually supported by `reference`
    (the real source document's raw text) — independent of M3's own
    internal citation check (rag/answer.py), which this is meant to
    cross-verify, not just re-trust.
    """
    messages = [
        Message(
            role=Role.USER,
            content=_registry.get("judge_groundedness", version=2).render(
                reference=wrap_untrusted("Reference document", reference),
                diagnosis=wrap_untrusted("Diagnosis to check", diagnosis),
            ),
        )
    ]
    result = await gateway.generate_structured(
        task_type=TaskType.JUDGE_GROUNDEDNESS,
        messages=messages,
        response_model=GroundednessJudgment,
    )
    return result.data
