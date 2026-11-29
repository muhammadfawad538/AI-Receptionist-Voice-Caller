"""Unit tests for chunk_into_sentences — pure, no LLM, no I/O. A fake
async generator stands in for an LLM's token stream.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from dispatch.api.voice.sentence_chunker import chunk_into_sentences


async def _deltas(*fragments: str) -> AsyncIterator[str]:
    for fragment in fragments:
        yield fragment


async def _collect(deltas: AsyncIterator[str]) -> list[str]:
    return [sentence async for sentence in chunk_into_sentences(deltas)]


@pytest.mark.asyncio
async def test_yields_a_complete_sentence_assembled_from_many_small_deltas() -> None:
    sentences = await _collect(_deltas("The ", "tech", "nician ", "is ", "on ", "the ", "way", "."))

    assert sentences == ["The technician is on the way."]


@pytest.mark.asyncio
async def test_yields_each_sentence_separately_in_order() -> None:
    sentences = await _collect(_deltas("First sentence. ", "Second one! ", "Third?"))

    assert sentences == ["First sentence.", "Second one!", "Third?"]


@pytest.mark.asyncio
async def test_a_decimal_price_does_not_get_split_at_the_decimal_point() -> None:
    """The actual domain-specific reason this isn't a naive
    split-on-period implementation — this product quotes real prices.
    """
    sentences = await _collect(_deltas("That filter costs $24.99 total."))

    assert sentences == ["That filter costs $24.99 total."]


@pytest.mark.asyncio
async def test_a_decimal_price_split_across_deltas_still_does_not_split() -> None:
    """The harder version of the same case: the decimal point and its
    digits arrive in SEPARATE deltas, exactly as real token streaming
    would produce them.
    """
    sentences = await _collect(_deltas("The cost is $24", ".", "99", " dollars."))

    assert sentences == ["The cost is $24.99 dollars."]


@pytest.mark.asyncio
async def test_a_final_sentence_with_no_trailing_punctuation_is_still_yielded() -> None:
    """The one failure mode this module must never produce: silently
    dropping a trailing sentence just because the stream ended before a
    period arrived.
    """
    sentences = await _collect(_deltas("This has no period at the end"))

    assert sentences == ["This has no period at the end"]


@pytest.mark.asyncio
async def test_empty_and_whitespace_only_input_yields_nothing() -> None:
    sentences = await _collect(_deltas("", "   ", ""))

    assert sentences == []


@pytest.mark.asyncio
async def test_no_deltas_at_all_yields_nothing() -> None:
    sentences = await _collect(_deltas())

    assert sentences == []
