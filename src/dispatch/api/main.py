"""The FastAPI app factory.

A factory function, not a module-level `app = FastAPI()`, so tests can
build a fresh app with overridden dependencies/state instead of sharing one
global instance across the whole test session.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from dispatch.api.errors import register_error_handlers
from dispatch.api.health import router as health_router
from dispatch.config import Settings, get_settings
from dispatch.db.session import create_engine
from dispatch.observability.logging import configure_logging, log_context


class RequestContextMiddleware:
    """Generate one request_id per request, bind it for every log line this
    request produces (see docs/adr/0002's log_context), expose it on
    `request.state` for the error handlers, and echo it back as a response
    header.

    Plain ASGI middleware, not a `BaseHTTPMiddleware` subclass: `call_next`
    runs the rest of the app in a separate task and streams the response
    back through an in-memory channel, which is the source of several
    documented `BaseHTTPMiddleware` gotchas (background tasks, response
    streaming, cancellation). This middleware only needs to read/write
    headers around the inner call, which plain ASGI does directly with no
    extra task or buffering.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = str(uuid.uuid4())
        scope.setdefault("state", {})
        scope["state"]["request_id"] = request_id

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        with log_context(request_id=request_id):
            await self.app(scope, receive, send_with_request_id)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Create the engine ONCE at startup, not per-request — an engine owns a
    connection pool, so creating one per request would mean every single
    request pays the cost of a fresh pool instead of reusing connections.
    """
    settings: Settings = get_settings()
    configure_logging(settings.log_level)

    try:
        app.state.engine = create_engine(settings)
    except ValueError:
        # APP_DATABASE_URL not configured — the app still starts (so
        # /health/live works and the process isn't crash-looping), but
        # /health/ready will correctly report "not_configured" rather than
        # silently pretending the database is fine.
        app.state.engine = None

    yield

    if app.state.engine is not None:
        await app.state.engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(title="Dispatch Agent", lifespan=lifespan)
    app.add_middleware(RequestContextMiddleware)
    register_error_handlers(app)
    app.include_router(health_router)
    return app


app = create_app()
