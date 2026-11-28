"""Token-aware document chunking.

Chunks by actual TOKEN count (via tiktoken), not characters or words — a
character/word count is a poor proxy for what actually fills an embedding
model's or LLM's context window, and being off by a meaningful margin
either wastes context or truncates important text.

Chunking is paragraph-aware: it tries to keep paragraphs whole and only
hard-splits a single paragraph that's bigger than the chunk size on its
own. Chunks overlap by design (docs/adr/0009's Step A): a critical
instruction split exactly at a chunk boundary would otherwise retrieve as
two incomplete halves.
"""

from __future__ import annotations

from dataclasses import dataclass

import tiktoken

# cl100k_base isn't tied to any one specific LLM — it's a stable, widely
# available tokenizer we use purely as a consistent token-counting ruler,
# not because any of our providers require this exact tokenization.
_ENCODING = tiktoken.get_encoding("cl100k_base")


@dataclass(frozen=True)
class TextChunk:
    index: int
    content: str
    token_count: int


def _count_tokens(text: str) -> int:
    return len(_ENCODING.encode(text))


def _split_long_paragraph(paragraph: str, max_tokens: int) -> list[str]:
    """A single paragraph bigger than max_tokens on its own: split by
    sentence first (keeps sentences whole), then by a hard token window
    if even one sentence alone exceeds max_tokens (e.g. a long unbroken
    technical spec line).
    """
    sentences = [s.strip() for s in paragraph.replace("\n", " ").split(". ") if s.strip()]
    pieces: list[str] = []
    current = ""
    for sentence in sentences:
        candidate = f"{current} {sentence}".strip() if current else sentence
        if _count_tokens(candidate) > max_tokens and current:
            pieces.append(current)
            current = sentence
        else:
            current = candidate
    if current:
        pieces.append(current)

    # Even one "sentence" might still be too long (e.g. no periods at all).
    final_pieces: list[str] = []
    for piece in pieces:
        if _count_tokens(piece) <= max_tokens:
            final_pieces.append(piece)
            continue
        tokens = _ENCODING.encode(piece)
        for start in range(0, len(tokens), max_tokens):
            final_pieces.append(_ENCODING.decode(tokens[start : start + max_tokens]))
    return final_pieces


def chunk_text(
    text: str,
    *,
    max_tokens: int = 300,
    overlap_tokens: int = 50,
) -> list[TextChunk]:
    """Split `text` into overlapping, token-bounded chunks.

    `overlap_tokens` of the END of each chunk is carried over as the START
    of the next one, so a boundary-spanning instruction still appears
    whole in at least one chunk.
    """
    if overlap_tokens >= max_tokens:
        raise ValueError("overlap_tokens must be smaller than max_tokens")

    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]

    # Normalize to a flat list of "units" no single one of which exceeds
    # max_tokens, before the greedy accumulation pass below.
    units: list[str] = []
    for paragraph in paragraphs:
        if _count_tokens(paragraph) <= max_tokens:
            units.append(paragraph)
        else:
            units.extend(_split_long_paragraph(paragraph, max_tokens))

    chunks: list[TextChunk] = []
    current_units: list[str] = []
    current_tokens = 0

    def _flush() -> None:
        if not current_units:
            return
        content = "\n\n".join(current_units)
        chunks.append(
            TextChunk(index=len(chunks), content=content, token_count=_count_tokens(content))
        )

    for unit in units:
        unit_tokens = _count_tokens(unit)
        if current_units and current_tokens + unit_tokens > max_tokens:
            _flush()
            # Carry the tail of the just-flushed chunk forward as overlap,
            # measured in tokens, not units.
            tail_tokens = _ENCODING.encode(current_units[-1])[-overlap_tokens:]
            overlap_text = _ENCODING.decode(tail_tokens) if tail_tokens else ""
            current_units = [overlap_text] if overlap_text else []
            current_tokens = _count_tokens(overlap_text) if overlap_text else 0

        current_units.append(unit)
        current_tokens += unit_tokens

    _flush()
    return chunks
