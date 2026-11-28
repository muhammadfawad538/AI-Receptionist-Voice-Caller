"""A single, consistent error envelope for every error response.

Why this exists: an unhandled exception's default behavior (in FastAPI, or
most frameworks) is to return the exception's own message and sometimes a
stack trace. That's a real production failure mode — it can leak internal
details (file paths, library versions, occasionally query fragments) to
whoever called the API. Every error this app returns goes through one of
the two handlers below instead, so the shape is always the same and never
includes anything internal.
"""

from __future__ import annotations

import logging
import uuid

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


class ErrorResponse(BaseModel):
    """The one shape every error response takes.

    `message` is always safe to show a caller. For an unhandled (bug-class)
    exception, that means a fixed generic string — never `str(exc)` — the
    real detail goes to the logs (with full context), not the response.
    """

    error: str
    message: str
    request_id: str | None = None


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def register_error_handlers(app: FastAPI) -> None:
    """Call once, from the app factory."""

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        # Deliberate (not leaking anything): exc.detail on an HTTPException is
        # always something a route author wrote on purpose to be user-facing
        # (e.g. raise HTTPException(404, "Booking not found")) — unlike an
        # unhandled exception's message below, which is never shown.
        return JSONResponse(
            status_code=exc.status_code,
            content=ErrorResponse(
                error="http_error",
                message=str(exc.detail),
                request_id=_request_id(request),
            ).model_dump(),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # NOT simply exc.errors(): Pydantic's error objects include the
        # submitted value verbatim under "input" (and sometimes "ctx") —
        # once a real endpoint takes a sensitive field, that would echo it
        # straight back in a validation error. Keep only loc/msg/type.
        # Also run through jsonable_encoder: an error's ctx/input can hold
        # a non-JSON-native type (Decimal, datetime, enum), and JSONResponse
        # calls json.dumps directly — without this, reporting a validation
        # error could itself crash as an unhandled 500.
        safe_details = jsonable_encoder(
            [{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
        )
        return JSONResponse(
            status_code=422,
            content=ErrorResponse(
                error="validation_error",
                message="Request validation failed.",
                request_id=_request_id(request),
            ).model_dump(exclude_none=True)
            | {"details": safe_details},
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        request_id = _request_id(request) or str(uuid.uuid4())
        # The real detail goes to the server's own logs, with full context
        # (request_id ties this log line back to this exact response) — not
        # to the caller, who gets only a fixed, generic message below.
        logger.exception(
            "unhandled_exception",
            extra={"request_id": request_id, "path": request.url.path},
        )
        return JSONResponse(
            status_code=500,
            content=ErrorResponse(
                error="internal_error",
                message="An unexpected error occurred.",
                request_id=request_id,
            ).model_dump(),
        )
