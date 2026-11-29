"""Unit tests for Gateway.generate_stream — fake streaming providers, no
real network. Proves the one rule that makes streaming different from
generate_structured: fallback only before the first chunk, never after.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence

import pytest

from dispatch.llm.gateway import Gateway
from dispatch.llm.router import ModelTier, Router, TaskType
from dispatch.llm.types import AllProvidersExhaustedError, Message, ProviderUnavailableError, Role


class FakeStreamingProvider:
    """Satisfies `StreamingLLMProvider` structurally. `fail_before` raises
    before yielding anything (the only failure case that can fall back);
    `fail_after` raises after `chunks` have already been yielded (the
    case that must propagate, not fall back).
    """

    def __init__(
        self,
        name: str,
        chunks: Sequence[str] = (),
        *,
        fail_before: Exception | None = None,
        fail_after: Exception | None = None,
    ) -> None:
        self.name = name
        self._chunks = list(chunks)
        self._fail_before = fail_before
        self._fail_after = fail_after
        self.calls: list[tuple[list[Message], str]] = []

    async def generate_stream(
        self, *, messages: list[Message], model: str, max_tokens: int | None = None
    ) -> AsyncIterator[str]:
        self.calls.append((messages, model))
        if self._fail_before is not None:
            raise self._fail_before
        for chunk in self._chunks:
            yield chunk
        if self._fail_after is not None:
            raise self._fail_after


class FakeNonStreamingProvider:
    """No `generate_stream` at all — a provider that only ever satisfied
    `LLMProvider`, same as GeminiProvider today. Must be skipped, not
    crash the gateway, when asked for a stream.
    """

    def __init__(self, name: str) -> None:
        self.name = name

    async def generate_structured(self, **_kwargs: object) -> object:
        raise AssertionError("not used by these tests")


def _router() -> Router:
    return Router(
        task_tiers={TaskType.CLASSIFY_CALL_INTENT: ModelTier.FAST},  # any registered task type
        provider_models={
            "primary": {ModelTier.FAST: "primary-fast-model"},
            "secondary": {ModelTier.FAST: "secondary-fast-model"},
        },
    )


def _messages() -> list[Message]:
    return [Message(role=Role.USER, content="say something")]


@pytest.mark.asyncio
async def test_generate_stream_yields_every_chunk_from_the_first_provider() -> None:
    provider = FakeStreamingProvider("primary", chunks=["Hello", " there", "."])
    gateway = Gateway([provider], _router())

    chunks = [
        c
        async for c in gateway.generate_stream(
            task_type=TaskType.CLASSIFY_CALL_INTENT, messages=_messages()
        )
    ]

    assert chunks == ["Hello", " there", "."]


@pytest.mark.asyncio
async def test_generate_stream_skips_a_provider_with_no_streaming_support() -> None:
    non_streaming = FakeNonStreamingProvider("legacy")
    streaming = FakeStreamingProvider("primary", chunks=["ok"])
    gateway = Gateway([non_streaming, streaming], _router())

    chunks = [
        c
        async for c in gateway.generate_stream(
            task_type=TaskType.CLASSIFY_CALL_INTENT, messages=_messages()
        )
    ]

    assert chunks == ["ok"]


@pytest.mark.asyncio
async def test_generate_stream_falls_back_when_a_provider_fails_before_any_chunk() -> None:
    failing = FakeStreamingProvider(
        "primary", fail_before=ProviderUnavailableError("primary", "down")
    )
    healthy = FakeStreamingProvider("secondary", chunks=["fallback worked"])
    gateway = Gateway([failing, healthy], _router())

    chunks = [
        c
        async for c in gateway.generate_stream(
            task_type=TaskType.CLASSIFY_CALL_INTENT, messages=_messages()
        )
    ]

    assert chunks == ["fallback worked"]


@pytest.mark.asyncio
async def test_generate_stream_does_not_fall_back_once_a_chunk_was_already_yielded() -> None:
    """The actual point of the design: a caller who already heard "The
    technician" can't have that un-said by silently switching to a
    different provider for the rest of the sentence — a mid-stream
    failure must propagate, not fall back.
    """
    dies_midway = FakeStreamingProvider(
        "primary",
        chunks=["The technician"],
        fail_after=ProviderUnavailableError("primary", "dropped mid-stream"),
    )
    never_reached = FakeStreamingProvider("secondary", chunks=["should not see this"])
    gateway = Gateway([dies_midway, never_reached], _router())

    collected: list[str] = []
    with pytest.raises(ProviderUnavailableError):
        async for chunk in gateway.generate_stream(
            task_type=TaskType.CLASSIFY_CALL_INTENT, messages=_messages()
        ):
            collected.append(chunk)

    assert collected == ["The technician"]
    assert never_reached.calls == []


@pytest.mark.asyncio
async def test_generate_stream_raises_when_every_streaming_provider_is_exhausted() -> None:
    first = FakeStreamingProvider(
        "primary", fail_before=ProviderUnavailableError("primary", "down")
    )
    second = FakeStreamingProvider(
        "secondary", fail_before=ProviderUnavailableError("secondary", "also down")
    )
    gateway = Gateway([first, second], _router())

    with pytest.raises(AllProvidersExhaustedError):
        async for _ in gateway.generate_stream(
            task_type=TaskType.CLASSIFY_CALL_INTENT, messages=_messages()
        ):
            pass
