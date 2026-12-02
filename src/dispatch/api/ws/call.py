"""The WebSocket route that drives M4's call graph turn-by-turn, live.
See docs/adr/0013 for the message protocol and the barge-in design.

`property_id`/`is_emergency` are accepted as query parameters on the
connection URL — the same "given input, not this layer's job to derive"
scope boundary M4 already drew around `CallState` (see `agents/state.py`).
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Protocol

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.agents.graph import build_call_graph
from dispatch.agents.persistence import persist_call_state
from dispatch.agents.phrasing import phrase_turn_response
from dispatch.agents.state import TERMINAL_STAGES, CallState
from dispatch.api.voice.sentence_chunker import chunk_into_sentences
from dispatch.api.ws.schemas import (
    BargeInMessage,
    ErrorMessage,
    ResponseCancelledMessage,
    ResponseChunkMessage,
    ResponseDoneMessage,
    incoming_message_adapter,
)
from dispatch.db.models import Call
from dispatch.db.tenant import tenant_session
from dispatch.guardrails.pii import safe_exception_summary
from dispatch.llm.gateway import Gateway
from dispatch.llm.types import AllProvidersExhaustedError, ProviderUnavailableError
from dispatch.memory.summarization import build_call_context
from dispatch.memory.turns import AGENT_ROLE, CALLER_ROLE, record_call_turn
from dispatch.observability.logging import log_context
from dispatch.rag.embeddings import EmbeddingProvider

router = APIRouter()
logger = logging.getLogger(__name__)


class _SendsJson(Protocol):
    """The one capability `_run_turn` actually needs from a WebSocket —
    narrower than depending on the concrete `fastapi.WebSocket` class,
    which is both more honest about the real dependency and lets a test
    drive a real turn with a trivial fake instead of a live socket.
    """

    async def send_json(self, data: Any) -> None: ...


async def _load_or_init_state(
    session: AsyncSession,
    *,
    call_id: uuid.UUID,
    tenant_id: uuid.UUID,
    property_id: uuid.UUID | None,
    is_emergency: bool,
    customer_question: str,
) -> CallState:
    """A call's FIRST turn creates its `Call` row; every later turn
    resumes from `calls.state_snapshot` — the same resume mechanism
    proved in M4's end-to-end tests, now actually driven live.

    A receptionist keeps taking questions after answering one instead of
    hanging up (docs/adr/0022) — a snapshot loaded at a TERMINAL stage
    means the PREVIOUS inquiry resolved, not that the call is over, since
    this function only runs when the caller just said something new.
    Rebuilding a fresh `CallState` (rather than mutating the loaded one)
    is what actually fixes the bug a live demo surfaced: leaving the old
    inquiry's `collected_summary`/`diagnosis_summary`/`booking_id` etc.
    in place fed stale context into the next inquiry's intent
    classification and let `_route_from_start` route the whole turn
    straight to END before any node ran, so every later inquiry in the
    call just re-phrased the FIRST inquiry's answer, no matter what was
    actually said. Resetting `stage` back to GREETING resumes through
    `greet` exactly like a brand new call — no graph-routing change
    needed, and `test_resuming_an_already_booked_call_does_not_create_a_second_booking`'s
    idempotency guarantee is untouched since that test calls
    `graph.ainvoke` directly, never through this function.
    """
    existing_snapshot = (
        await session.execute(select(Call.state_snapshot).where(Call.id == call_id))
    ).scalar_one_or_none()
    if existing_snapshot is not None:
        state = CallState.model_validate(existing_snapshot)
        if state.stage in TERMINAL_STAGES:
            state = CallState(
                call_id=state.call_id,
                tenant_id=state.tenant_id,
                customer_id=state.customer_id,
                property_id=property_id,
                is_emergency=is_emergency,
                next_turn_index=state.next_turn_index,
                summary_so_far=state.summary_so_far,
                summarized_up_to_turn_index=state.summarized_up_to_turn_index,
            )
        state.customer_question = customer_question
        return state

    session.add(Call(id=call_id, tenant_id=tenant_id))
    await session.flush()
    return CallState(
        call_id=call_id,
        tenant_id=tenant_id,
        property_id=property_id,
        customer_question=customer_question,
        is_emergency=is_emergency,
    )


async def _run_turn(
    websocket: _SendsJson,
    session_factory: async_sessionmaker[AsyncSession],
    gateway: Gateway,
    embedder: EmbeddingProvider,
    *,
    call_id: uuid.UUID,
    tenant_id: uuid.UUID,
    property_id: uuid.UUID | None,
    is_emergency: bool,
    transcript_text: str,
    turn_id: str,
) -> None:
    """Runs exactly one turn: a real graph invocation, then a streamed,
    sentence-chunked spoken response. Cancellable at any point by the
    caller (see `call_websocket`'s barge-in handling) — `asyncio.CancelledError`
    is caught here only to tell the client a `response_cancelled`, then
    re-raised so the task actually ends cancelled, not swallowed.

    NEVER logs `transcript_text` itself — see
    `observability.logging`'s own PII policy; only `turn_id` and timing.
    """
    with log_context(tenant_id=str(tenant_id), call_id=str(call_id)):
        turn_started_at = time.monotonic()
        logger.info("turn_started", extra={"turn_id": turn_id})
        try:
            async with tenant_session(session_factory, tenant_id) as session:
                state = await _load_or_init_state(
                    session,
                    call_id=call_id,
                    tenant_id=tenant_id,
                    property_id=property_id,
                    is_emergency=is_emergency,
                    customer_question=transcript_text,
                )
                await record_call_turn(
                    session,
                    tenant_id=tenant_id,
                    call_id=call_id,
                    turn_index=state.next_turn_index,
                    role=CALLER_ROLE,
                    content=transcript_text,
                )
                state.next_turn_index += 1
                graph = build_call_graph(session, gateway, embedder)
                result = await graph.ainvoke(state)
            final_state = CallState.model_validate(result)
            logger.info(
                "graph_turn_completed",
                extra={
                    "turn_id": turn_id,
                    "stage": final_state.stage.value,
                    "elapsed_ms": int((time.monotonic() - turn_started_at) * 1000),
                },
            )

            async with tenant_session(session_factory, tenant_id) as session:
                prior_turns_context = await build_call_context(session, gateway, final_state)
                # build_call_context may have updated the rolling-summary
                # cache in place — persist it so the NEXT turn reuses it
                # instead of re-summarizing from scratch (M6 staff review).
                await persist_call_state(session, final_state)

            first_chunk_logged = False
            spoken_sentences: list[str] = []
            async for sentence in chunk_into_sentences(
                phrase_turn_response(gateway, final_state, prior_turns_context=prior_turns_context)
            ):
                if not first_chunk_logged:
                    logger.info(
                        "first_response_chunk_ready",
                        extra={
                            "turn_id": turn_id,
                            "elapsed_ms": int((time.monotonic() - turn_started_at) * 1000),
                        },
                    )
                    first_chunk_logged = True
                spoken_sentences.append(sentence)
                await websocket.send_json(
                    ResponseChunkMessage(turn_id=turn_id, text=sentence).model_dump()
                )

            await websocket.send_json(ResponseDoneMessage(turn_id=turn_id).model_dump())

            if spoken_sentences:
                async with tenant_session(session_factory, tenant_id) as session:
                    await record_call_turn(
                        session,
                        tenant_id=tenant_id,
                        call_id=call_id,
                        turn_index=final_state.next_turn_index,
                        role=AGENT_ROLE,
                        content=" ".join(spoken_sentences),
                    )
                    final_state.next_turn_index += 1
                    await persist_call_state(session, final_state)

            logger.info(
                "turn_completed",
                extra={
                    "turn_id": turn_id,
                    "elapsed_ms": int((time.monotonic() - turn_started_at) * 1000),
                },
            )
        except asyncio.CancelledError:
            logger.info("turn_cancelled", extra={"turn_id": turn_id})
            await websocket.send_json(ResponseCancelledMessage(turn_id=turn_id).model_dump())
            raise
        except (AllProvidersExhaustedError, ProviderUnavailableError) as exc:
            # Graceful, specific degradation (M7, docs/adr/0015) — every
            # LLM provider being down is a real, if rare, failure mode,
            # and a caller should hear something closer to "we'll call
            # you back" than a generic technical error. Catches BOTH: the
            # Gateway's own fallback-exhaustion (AllProvidersExhaustedError)
            # AND a bare ProviderUnavailableError from the embedding call,
            # which doesn't go through the Gateway's multi-provider
            # fallback chain at all — found while writing this module's
            # own real test for the outage path, not assumed.
            logger.error(
                "turn_failed_all_providers_down",
                extra={"turn_id": turn_id, "error_summary": safe_exception_summary(exc)},
            )
            await websocket.send_json(
                ErrorMessage(
                    message=(
                        "I'm having trouble connecting to our system right now. "
                        "I'll have someone from our team follow up with you shortly."
                    )
                ).model_dump()
            )
        except Exception as exc:
            # safe_exception_summary (M7, docs/adr/0015) closes the exact
            # PII-logging gap M5's staff review found: logger.exception's
            # automatic formatting isn't covered by the _FORBIDDEN_KEYS
            # guard, since that only inspects extra= keys, never the
            # exception's own str(). A ValidationError specifically
            # embeds its raw offending value there — customer_question
            # (raw caller speech) is the one field in CallState that
            # could realistically surface this way on a future schema
            # mismatch.
            logger.error(
                "turn_failed",
                extra={"turn_id": turn_id, "error_summary": safe_exception_summary(exc)},
            )
            await websocket.send_json(
                ErrorMessage(message="Something went wrong on this turn.").model_dump()
            )


@router.websocket("/ws/call/{call_id}")
async def call_websocket(
    websocket: WebSocket,
    call_id: uuid.UUID,
    tenant_id: uuid.UUID,
    property_id: uuid.UUID | None = None,
    is_emergency: bool = False,
) -> None:
    session_factory = getattr(websocket.app.state, "session_factory", None)
    gateway = getattr(websocket.app.state, "gateway", None)
    embedder = getattr(websocket.app.state, "embedder", None)
    rate_limiter = getattr(websocket.app.state, "rate_limiter", None)
    if session_factory is None or gateway is None or embedder is None or rate_limiter is None:
        await websocket.close(code=1011, reason="server not fully configured")
        return

    await websocket.accept()
    current_task: asyncio.Task[None] | None = None

    try:
        while True:
            raw = await websocket.receive_json()
            try:
                message = incoming_message_adapter.validate_python(raw)
            except ValidationError:
                await websocket.send_json(ErrorMessage(message="Malformed message.").model_dump())
                continue

            # A new transcript arriving while a turn is still in flight IS
            # a barge-in too — the caller spoke again, whether or not the
            # browser separately detected and sent an explicit barge_in.
            if current_task is not None and not current_task.done():
                current_task.cancel()

            if isinstance(message, BargeInMessage):
                continue

            # Checked only for a real transcript, never for barge-in —
            # a barge-in doesn't consume any LLM budget, so limiting it
            # would just be an extra way to block a caller for free.
            if not await rate_limiter.allow(str(tenant_id)):
                await websocket.send_json(
                    ErrorMessage(
                        message=(
                            "We're experiencing high demand right now — please try again shortly."
                        )
                    ).model_dump()
                )
                continue

            turn_id = str(uuid.uuid4())
            current_task = asyncio.create_task(
                _run_turn(
                    websocket,
                    session_factory,
                    gateway,
                    embedder,
                    call_id=call_id,
                    tenant_id=tenant_id,
                    property_id=property_id,
                    is_emergency=is_emergency,
                    transcript_text=message.text,
                    turn_id=turn_id,
                )
            )
    except WebSocketDisconnect:
        if current_task is not None:
            current_task.cancel()
