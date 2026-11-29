"""Unit tests for build_call_context's threshold logic — fake gateway,
no real network. Proves the actual point from docs/adr/0014: the
trigger is a token-length estimate, not a turn count.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from dispatch.db.models import CallTurn
from dispatch.llm.gateway import Gateway
from dispatch.llm.router import ModelTier, Router, TaskType
from dispatch.llm.types import GenerationUsage, StructuredGenerationResult
from dispatch.memory.summarization import (
    _KEEP_RECENT_TURNS,
    _SUMMARIZE_THRESHOLD_TOKENS,
    build_call_context,
)


class _FakeResult:
    def __init__(self, turns: list[CallTurn]) -> None:
        self._turns = turns

    def scalars(self) -> _FakeResult:
        return self

    def all(self) -> list[CallTurn]:
        return self._turns


class _FakeSession:
    """Just enough of AsyncSession for build_call_context's one query."""

    def __init__(self, turns: list[CallTurn]) -> None:
        self._turns = turns

    async def execute(self, _stmt: object) -> _FakeResult:
        return _FakeResult(self._turns)


class FakeProvider:
    name = "fake"

    def __init__(self, summary: str) -> None:
        self._summary = summary
        self.calls = 0

    async def generate_structured(self, *, messages, response_model, model, max_tokens=None):  # type: ignore[no-untyped-def]
        self.calls += 1
        return StructuredGenerationResult(
            data=response_model.model_validate({"summary": self._summary}),
            provider=self.name,
            model=model,
            usage=GenerationUsage(total_tokens=10),
        )


def _router() -> Router:
    return Router(
        task_tiers={TaskType.SUMMARIZE_CALL_HISTORY: ModelTier.FAST},
        provider_models={"fake": {ModelTier.FAST: "fake-model"}},
    )


def _turn(index: int, role: str, content: str) -> CallTurn:
    turn = CallTurn(
        tenant_id=uuid.uuid4(),
        call_id=uuid.uuid4(),
        turn_index=index,
        role=role,
        content=content,
    )
    turn.created_at = datetime.now(UTC)
    return turn


@pytest.mark.asyncio
async def test_no_turns_yet_returns_a_plain_placeholder() -> None:
    gateway = Gateway([FakeProvider("unused")], _router())
    session = _FakeSession([])

    result = await build_call_context(
        session,
        gateway,
        tenant_id=uuid.uuid4(),
        call_id=uuid.uuid4(),  # type: ignore[arg-type]
    )

    assert result == "(no prior turns in this call)"


@pytest.mark.asyncio
async def test_a_short_call_is_returned_verbatim_without_summarizing() -> None:
    """Below the token threshold — no LLM call happens at all."""
    provider = FakeProvider("unused")
    gateway = Gateway([provider], _router())
    turns = [_turn(0, "caller", "my furnace is making a noise"), _turn(1, "agent", "I see")]
    session = _FakeSession(turns)

    result = await build_call_context(
        session,
        gateway,
        tenant_id=uuid.uuid4(),
        call_id=uuid.uuid4(),  # type: ignore[arg-type]
    )

    assert "my furnace is making a noise" in result
    assert provider.calls == 0


@pytest.mark.asyncio
async def test_many_short_turns_do_not_trigger_summarization_just_from_count() -> None:
    """The actual point: a turn COUNT alone must not trigger this — ten
    one-word turns are far below the real token threshold.
    """
    provider = FakeProvider("unused")
    gateway = Gateway([provider], _router())
    turns = [_turn(i, "caller" if i % 2 == 0 else "agent", "yes") for i in range(10)]
    session = _FakeSession(turns)

    await build_call_context(
        session,
        gateway,
        tenant_id=uuid.uuid4(),
        call_id=uuid.uuid4(),  # type: ignore[arg-type]
    )

    assert provider.calls == 0


@pytest.mark.asyncio
async def test_a_long_transcript_past_the_threshold_triggers_summarization() -> None:
    provider = FakeProvider("condensed summary of the earlier conversation")
    gateway = Gateway([provider], _router())
    # Comfortably over the threshold: repeat a long sentence many times.
    long_sentence = "the customer described a detailed furnace problem in great depth. " * 50
    turns = [_turn(i, "caller" if i % 2 == 0 else "agent", long_sentence) for i in range(10)]
    session = _FakeSession(turns)

    result = await build_call_context(
        session,
        gateway,
        tenant_id=uuid.uuid4(),
        call_id=uuid.uuid4(),  # type: ignore[arg-type]
    )

    assert provider.calls == 1
    assert "condensed summary of the earlier conversation" in result
    assert "Most recent turns" in result


@pytest.mark.asyncio
async def test_the_most_recent_turns_always_stay_verbatim_even_when_summarized() -> None:
    provider = FakeProvider("a summary")
    gateway = Gateway([provider], _router())
    long_sentence = "detailed description. " * 50
    turns = [
        _turn(i, "caller" if i % 2 == 0 else "agent", long_sentence)
        for i in range(_KEEP_RECENT_TURNS + 4)
    ]
    turns[-1].content = "the final, most recent thing said"
    session = _FakeSession(turns)

    result = await build_call_context(
        session,
        gateway,
        tenant_id=uuid.uuid4(),
        call_id=uuid.uuid4(),  # type: ignore[arg-type]
    )

    assert "the final, most recent thing said" in result


def test_threshold_constants_are_sane() -> None:
    assert _SUMMARIZE_THRESHOLD_TOKENS > 0
    assert _KEEP_RECENT_TURNS > 0
