"""Unit tests for the call WebSocket's PROTOCOL and concurrency mechanics
— turn_id generation, barge-in cancellation, malformed-message handling
— with `_run_turn` itself replaced by a fake. Driving a REAL graph
invocation through a real DB/LLM is T6's job (the end-to-end proof);
this file is about the one thing T4 actually built: the connection loop.
"""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from dispatch.api.main import create_app
from dispatch.api.ws.schemas import ResponseCancelledMessage, ResponseChunkMessage

CALL_ID = uuid.uuid4()
TENANT_ID = uuid.uuid4()
PROPERTY_ID = uuid.uuid4()
_WS_URL = f"/ws/call/{CALL_ID}?tenant_id={TENANT_ID}&property_id={PROPERTY_ID}"


class _AlwaysAllowRateLimiter:
    """rate_limiter.allow() is called directly by call_websocket itself
    (not inside the mocked-out _run_turn), so unlike session_factory/
    gateway/embedder below, a bare sentinel object won't do here — it
    actually needs a working `allow()` method.
    """

    async def allow(self, _tenant_id: str) -> bool:
        return True


def _app_with_fake_dependencies() -> object:
    app = create_app()
    app.state.engine = None
    # Non-None sentinels: _run_turn is mocked out in every test below, so
    # these values are never actually used — only their presence matters,
    # since call_websocket refuses the connection if any is None.
    app.state.session_factory = object()
    app.state.gateway = object()
    app.state.embedder = object()
    app.state.rate_limiter = _AlwaysAllowRateLimiter()
    return app


async def _slow_echo_turn(websocket, *_args, transcript_text, turn_id, **_kwargs):  # type: ignore[no-untyped-def]
    try:
        await websocket.send_json(
            ResponseChunkMessage(turn_id=turn_id, text=f"echo: {transcript_text}").model_dump()
        )
        await asyncio.sleep(10)
    except asyncio.CancelledError:
        await websocket.send_json(ResponseCancelledMessage(turn_id=turn_id).model_dump())
        raise


def test_a_transcript_starts_a_turn_with_a_server_generated_turn_id() -> None:
    app = _app_with_fake_dependencies()
    with (
        patch("dispatch.api.ws.call._run_turn", side_effect=_slow_echo_turn),
        TestClient(app).websocket_connect(_WS_URL) as ws,
    ):
        ws.send_json({"type": "transcript", "text": "my furnace is broken"})
        chunk = ws.receive_json()

    assert chunk["type"] == "response_chunk"
    assert chunk["text"] == "echo: my furnace is broken"
    # A real, server-generated turn_id — not echoed from the client,
    # which never sent one at all (see docs/adr/0013's Step B answer).
    uuid.UUID(chunk["turn_id"])


def test_barge_in_cancels_the_in_flight_turn() -> None:
    app = _app_with_fake_dependencies()
    with (
        patch("dispatch.api.ws.call._run_turn", side_effect=_slow_echo_turn),
        TestClient(app).websocket_connect(_WS_URL) as ws,
    ):
        ws.send_json({"type": "transcript", "text": "first utterance"})
        first_chunk = ws.receive_json()

        ws.send_json({"type": "barge_in"})
        cancelled = ws.receive_json()

    assert cancelled["type"] == "response_cancelled"
    assert cancelled["turn_id"] == first_chunk["turn_id"]


def test_a_new_transcript_while_a_turn_is_in_flight_also_cancels_it() -> None:
    """A barge-in doesn't require the browser to have detected speech and
    sent an explicit barge_in message first — a second transcript arriving
    before the first turn finished is itself proof the caller interrupted.
    """
    app = _app_with_fake_dependencies()
    with (
        patch("dispatch.api.ws.call._run_turn", side_effect=_slow_echo_turn),
        TestClient(app).websocket_connect(_WS_URL) as ws,
    ):
        ws.send_json({"type": "transcript", "text": "first utterance"})
        first_chunk = ws.receive_json()

        ws.send_json({"type": "transcript", "text": "actually never mind, second thing"})
        cancelled = ws.receive_json()
        second_chunk = ws.receive_json()

    assert cancelled["type"] == "response_cancelled"
    assert cancelled["turn_id"] == first_chunk["turn_id"]
    assert second_chunk["type"] == "response_chunk"
    assert second_chunk["turn_id"] != first_chunk["turn_id"]
    assert second_chunk["text"] == "echo: actually never mind, second thing"


def test_a_malformed_message_gets_an_error_without_killing_the_connection() -> None:
    app = _app_with_fake_dependencies()
    with (
        patch("dispatch.api.ws.call._run_turn", side_effect=_slow_echo_turn),
        TestClient(app).websocket_connect(_WS_URL) as ws,
    ):
        ws.send_json({"type": "nonsense"})
        error = ws.receive_json()

        # The connection is still alive afterward.
        ws.send_json({"type": "transcript", "text": "still works"})
        chunk = ws.receive_json()

    assert error["type"] == "error"
    assert chunk["type"] == "response_chunk"


def test_connection_is_refused_when_the_server_is_not_fully_configured() -> None:
    app = create_app()
    app.state.engine = None
    app.state.session_factory = None
    app.state.gateway = None
    app.state.embedder = None

    with pytest.raises(WebSocketDisconnect), TestClient(app).websocket_connect(_WS_URL):
        pass
