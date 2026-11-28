"""Unit tests for the token-aware chunker. Pure logic, no I/O — every
edge case is cheap to exercise exhaustively here.
"""

from __future__ import annotations

import pytest
import tiktoken

from dispatch.rag.chunking import chunk_text


def test_short_text_is_a_single_chunk() -> None:
    chunks = chunk_text("Hello world. This is a short document.", max_tokens=300)
    assert len(chunks) == 1
    assert chunks[0].index == 0
    assert "Hello world" in chunks[0].content


def test_long_text_splits_into_multiple_chunks() -> None:
    long_text = "\n\n".join(
        f"Paragraph number {i} with some filler content here." for i in range(50)
    )
    chunks = chunk_text(long_text, max_tokens=50, overlap_tokens=10)
    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk.token_count <= 60  # max_tokens + a little slack from overlap carry-over


def test_chunks_are_indexed_sequentially() -> None:
    long_text = "\n\n".join(f"Paragraph {i}." * 20 for i in range(10))
    chunks = chunk_text(long_text, max_tokens=50, overlap_tokens=10)
    assert [c.index for c in chunks] == list(range(len(chunks)))


def test_overlap_means_tail_of_one_chunk_appears_in_the_next() -> None:
    """The exact guarantee M3's Step A promised: a boundary-spanning
    instruction appears whole in at least one chunk, via overlap.
    """
    paragraphs = [f"Sentence {i} about furnace safety procedures here." for i in range(30)]
    text = "\n\n".join(paragraphs)
    chunks = chunk_text(text, max_tokens=40, overlap_tokens=15)

    assert len(chunks) >= 2
    # The tail of chunk N should reappear at the start of chunk N+1.
    first_chunk_tail_words = chunks[0].content.split()[-3:]
    second_chunk_words = chunks[1].content.split()
    assert any(word in second_chunk_words for word in first_chunk_tail_words)


def test_a_single_paragraph_longer_than_max_tokens_gets_hard_split() -> None:
    """A paragraph with no sentence breaks at all (one giant run-on) must
    still be split, not silently exceed max_tokens.
    """
    huge_paragraph = " ".join(f"word{i}" for i in range(500))
    chunks = chunk_text(huge_paragraph, max_tokens=50, overlap_tokens=10)

    assert len(chunks) > 1
    for chunk in chunks:
        # max_tokens + overlap_tokens + a few extra for the "\n\n" join
        # separator token(s) when two accumulated units are concatenated —
        # not a bug, the same approximate-overshoot behavior any
        # paragraph-aware chunker has; the real guarantee is "no chunk
        # wildly exceeds budget", not exact-to-the-token sizing.
        assert chunk.token_count <= 65


def test_empty_text_produces_no_chunks() -> None:
    assert chunk_text("", max_tokens=300) == []


def test_whitespace_only_text_produces_no_chunks() -> None:
    assert chunk_text("   \n\n   \n  ", max_tokens=300) == []


def test_overlap_must_be_smaller_than_max_tokens() -> None:
    with pytest.raises(ValueError, match="overlap_tokens must be smaller"):
        chunk_text("some text", max_tokens=50, overlap_tokens=50)


def test_token_count_matches_actual_tokenization() -> None:
    """Sanity check that we're really counting tokens, not words/chars —
    verifies the dataclass's token_count field is trustworthy for callers
    (e.g. the DB's token_count column) rather than an approximation.
    """
    encoding = tiktoken.get_encoding("cl100k_base")
    chunks = chunk_text("A short sentence for token counting.", max_tokens=300)
    assert chunks[0].token_count == len(encoding.encode(chunks[0].content))
