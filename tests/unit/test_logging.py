"""Unit tests for structured JSON logging: parseability, correlation IDs,
PII redaction, and per-task isolation (the actual point of using contextvars).
"""

from __future__ import annotations

import asyncio
import io
import json
import logging

import pytest

from dispatch.observability.logging import ContextFilter, JsonFormatter, bind_context, log_context


def _make_logger(stream: io.StringIO) -> logging.Logger:
    """A logger wired to our JSON formatter, writing to an in-memory stream."""
    logger = logging.getLogger(f"test.{id(stream)}")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    logger.propagate = False

    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(ContextFilter())
    logger.addHandler(handler)
    return logger


def test_log_line_is_valid_json_with_required_fields() -> None:
    stream = io.StringIO()
    logger = _make_logger(stream)

    # log_context, not bare bind_context: a raw bind_context here would leak
    # these IDs into every later test that runs in the same process — the
    # exact bug class the context-manager fix below exists to prevent.
    with log_context(request_id="req-1", tenant_id="tenant-a", call_id="call-9"):
        logger.info("booking confirmed")

    line = json.loads(stream.getvalue().strip())
    assert line["message"] == "booking confirmed"
    assert line["level"] == "INFO"
    assert line["request_id"] == "req-1"
    assert line["tenant_id"] == "tenant-a"
    assert line["call_id"] == "call-9"


def test_forbidden_pii_keys_are_redacted_not_logged() -> None:
    stream = io.StringIO()
    logger = _make_logger(stream)

    logger.info("call received", extra={"raw_speech": "my address is 123 Main St"})

    line = json.loads(stream.getvalue().strip())
    assert "raw_speech" not in line
    assert line["raw_speech_REDACTED"] is True
    assert "123 Main St" not in stream.getvalue()


async def _log_with_isolated_context(
    logger: logging.Logger, call_id: str, stream: io.StringIO
) -> None:
    """Simulate one concurrent call: bind its own call_id, then log."""
    bind_context(call_id=call_id)
    await asyncio.sleep(0)  # yield control, so the other task's bind can interleave
    logger.info("processing turn")


@pytest.mark.asyncio
async def test_concurrent_calls_do_not_bleed_context() -> None:
    """Two interleaved async calls must not see each other's call_id.

    This is the actual reason to use contextvars instead of a module-level
    global: a thread-local would be shared by every task on the same event
    loop thread, so call A's ID could leak into call B's log lines.
    """
    stream = io.StringIO()
    logger = _make_logger(stream)

    await asyncio.gather(
        _log_with_isolated_context(logger, "call-A", stream),
        _log_with_isolated_context(logger, "call-B", stream),
    )

    lines = [json.loads(line) for line in stream.getvalue().strip().splitlines()]
    call_ids = {line["call_id"] for line in lines}
    assert call_ids == {"call-A", "call-B"}


def test_log_context_resets_after_the_block() -> None:
    """After the `with` block exits, the bound IDs must not leak into later log lines."""
    stream = io.StringIO()
    logger = _make_logger(stream)

    with log_context(call_id="call-inside"):
        logger.info("inside the block")
    logger.info("after the block")

    lines = [json.loads(line) for line in stream.getvalue().strip().splitlines()]
    assert lines[0]["call_id"] == "call-inside"
    assert lines[1]["call_id"] is None


def test_log_context_resets_even_when_the_block_raises() -> None:
    """A failure inside the block must not leave call_id bound for whatever runs next —
    this is the exact bug `bind_context` alone (without try/finally) would allow.
    """
    stream = io.StringIO()
    logger = _make_logger(stream)

    with pytest.raises(ValueError, match="boom"), log_context(call_id="call-doomed"):
        raise ValueError("boom")

    logger.info("after the exception")
    line = json.loads(stream.getvalue().strip())
    assert line["call_id"] is None
