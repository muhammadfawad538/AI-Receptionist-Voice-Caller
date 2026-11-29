"""Buffers an LLM's streamed text deltas until a complete sentence is
available, then yields it. The one translation step between a token
stream and the browser's `SpeechSynthesis` API, which takes whole
utterances, not individual words or tokens (see docs/adr/0013).

Pure, no I/O, no LLM — testable with nothing but a fake async iterator of
string fragments.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

_SENTENCE_ENDINGS = frozenset(".!?")


def _find_sentence_boundary(text: str) -> int | None:
    """Index of the first character that actually ends a sentence, or
    None if nothing in `text` yet does.

    Deliberately simple, not a full NLP sentence segmenter — "Mr. Smith"
    getting split on that period is an accepted, minor UX quirk, not a
    bug this module exists to solve. The one case worth handling
    specifically for THIS product: a decimal price like "$24.99" — a
    period immediately followed by a digit is a decimal point, not a
    sentence end, and splitting it would make the agent audibly say
    "twenty-four. ninety-nine" as two disjoint utterances. `!`/`?` have
    no equivalent ambiguity and always end a sentence immediately.
    """
    for i, ch in enumerate(text):
        if ch not in _SENTENCE_ENDINGS:
            continue
        if ch == ".":
            next_char = text[i + 1] if i + 1 < len(text) else None
            if next_char is None:
                # Could still turn out to be "$24" + ".99" not yet
                # buffered — wait for more text rather than guess. If the
                # stream genuinely ends here, the trailing flush below
                # still yields it.
                continue
            if next_char.isdigit():
                continue
        return i
    return None


async def chunk_into_sentences(deltas: AsyncIterator[str]) -> AsyncIterator[str]:
    """Yields each complete sentence as soon as the buffer contains one,
    in order. Whatever text remains unterminated when `deltas` ends is
    yielded too — silently dropping a final sentence with no trailing
    punctuation is the one failure mode this must never produce.
    """
    buffer = ""
    async for delta in deltas:
        buffer += delta
        while (boundary := _find_sentence_boundary(buffer)) is not None:
            sentence, buffer = buffer[: boundary + 1], buffer[boundary + 1 :]
            stripped = sentence.strip()
            if stripped:
                yield stripped

    stripped = buffer.strip()
    if stripped:
        yield stripped
