"""The WebSocket message protocol between the browser's call screen and
this server. See docs/adr/0013 for why `turn_id` is server-generated and
why barge-in is two deliberately decoupled halves.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, TypeAdapter


class TranscriptMessage(BaseModel):
    """A final speech-to-text transcript from the browser — one caller
    utterance, ready to drive one turn through the call graph.
    """

    type: Literal["transcript"] = "transcript"
    text: str = Field(min_length=1)


class BargeInMessage(BaseModel):
    """The caller started talking while the agent's previous turn was
    still streaming a response — cancel it server-side. The browser's own
    half of barge-in (stopping local TTS playback) already happened
    before this message was even sent, with zero network round trip.
    """

    type: Literal["barge_in"] = "barge_in"


IncomingMessage = Annotated[TranscriptMessage | BargeInMessage, Field(discriminator="type")]
incoming_message_adapter: TypeAdapter[TranscriptMessage | BargeInMessage] = TypeAdapter(
    IncomingMessage
)


class ResponseChunkMessage(BaseModel):
    """One complete sentence, ready for the browser's SpeechSynthesis API."""

    type: Literal["response_chunk"] = "response_chunk"
    turn_id: str
    text: str


class ResponseDoneMessage(BaseModel):
    type: Literal["response_done"] = "response_done"
    turn_id: str


class ResponseCancelledMessage(BaseModel):
    """Sent when a turn was interrupted (by a barge_in, or by a new
    transcript arriving before the previous turn finished) before it
    completed — the client discards anything already queued for this
    `turn_id` that it hasn't spoken yet.
    """

    type: Literal["response_cancelled"] = "response_cancelled"
    turn_id: str


class ErrorMessage(BaseModel):
    type: Literal["error"] = "error"
    message: str
