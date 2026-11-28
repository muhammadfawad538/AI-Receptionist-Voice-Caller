"""Structured JSON logging with request/tenant/call correlation IDs.

Why JSON, and why context IDs:
- A live call touches many components (API handler, LLM gateway, tools, DB).
  A free-text log line like "booking failed" is useless across thousands of
  calls. Every line here carries `request_id`, and when known, `tenant_id`
  and `call_id`, so you can filter one call's entire timeline.
- We deliberately do NOT log raw caller speech or other PII by default. Logs
  are long-retained and widely accessible (CI artifacts, hosting dashboards),
  which makes them a bad place for personal data. Call transcripts belong in
  the database behind the same tenant-scoped access control as everything
  else, not in logs.
- JSON output means the hosting platform's log collector can parse, filter
  and index every field without regex scraping.
"""

from __future__ import annotations

import contextvars
import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

# Context vars, not thread-locals: this process is asyncio-based, and many
# "requests" interleave on one thread. contextvars follow the async task,
# not the OS thread, so concurrent calls don't bleed their IDs into each
# other's log lines.
_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)
_tenant_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("tenant_id", default=None)
_call_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("call_id", default=None)

# Fields that must never reach a log line. Defense in depth: even if a caller
# accidentally passes one of these in `extra`, it gets dropped and flagged
# rather than silently logged.
#
# LIMITATION: this only matches exact top-level key names in `extra`. A
# nested value, e.g. `extra={"customer": {"address": "..."}}`, is NOT caught
# — the key "customer" isn't forbidden, and we don't recurse into values.
# This is a cheap guard against an obvious mistake, not a PII scanner. Real
# redaction (recursive, content-aware, covering transcripts and documents)
# is M7 (guardrails)'s job. Until M7 lands, nothing in this codebase should
# pass raw caller/customer data through `extra=` at all.
_FORBIDDEN_KEYS = frozenset({"raw_speech", "transcript", "phone_number", "address", "ssn"})

# Computed once at import time, not per log line: these are the attribute
# names every stdlib LogRecord already carries, so we know which `extra`
# keys are actually caller-supplied. Building a throwaway LogRecord inside
# format() would mean doing this allocation on every single log call.
_RESERVED_LOG_RECORD_KEYS = frozenset(logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys())


class ContextFilter(logging.Filter):
    """Attach the current request/tenant/call IDs to every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = _request_id.get()
        record.tenant_id = _tenant_id.get()
        record.call_id = _call_id.get()
        return True


class JsonFormatter(logging.Formatter):
    """Render each log record as one JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", None),
            "tenant_id": getattr(record, "tenant_id", None),
            "call_id": getattr(record, "call_id", None),
        }

        # `extra={...}` fields passed by the caller, minus anything forbidden.
        reserved = _RESERVED_LOG_RECORD_KEYS | payload.keys()
        for key, value in record.__dict__.items():
            if key in reserved:
                continue
            if key in _FORBIDDEN_KEYS:
                payload[f"{key}_REDACTED"] = True
                continue
            payload[key] = value

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Install the JSON handler on the root logger. Call once, at process start."""
    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()

    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(ContextFilter())
    root.addHandler(handler)


def bind_context(
    *,
    request_id: str | None = None,
    tenant_id: str | None = None,
    call_id: str | None = None,
) -> list[contextvars.Token[str | None]]:
    """Set correlation IDs for the current async task. Returns tokens to reset() with.

    Low-level primitive. Prefer `log_context()` below, which resets
    automatically — a caller that forgets to reset these tokens (especially
    on an exception path) leaks one call's IDs into whatever runs next on
    the same context, defeating the whole point of using contextvars.
    """
    tokens: list[contextvars.Token[str | None]] = []
    if request_id is not None:
        tokens.append(_request_id.set(request_id))
    if tenant_id is not None:
        tokens.append(_tenant_id.set(tenant_id))
    if call_id is not None:
        tokens.append(_call_id.set(call_id))
    return tokens


def _reset_context(tokens: list[contextvars.Token[str | None]]) -> None:
    """Undo `bind_context`, in reverse order, restoring whatever was set before.

    Each token already knows which ContextVar it belongs to (`token.var`), so
    no need to track that mapping separately here.
    """
    for token in reversed(tokens):
        token.var.reset(token)


@contextmanager
def log_context(
    *,
    request_id: str | None = None,
    tenant_id: str | None = None,
    call_id: str | None = None,
) -> Iterator[None]:
    """Bind correlation IDs for the duration of this block, guaranteed to reset after —
    including when the block raises. This is what FastAPI middleware (M1) and the
    call graph (M4) should use, instead of calling `bind_context` directly.
    """
    tokens = bind_context(request_id=request_id, tenant_id=tenant_id, call_id=call_id)
    try:
        yield
    finally:
        _reset_context(tokens)
