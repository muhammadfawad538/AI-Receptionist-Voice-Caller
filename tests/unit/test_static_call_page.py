"""The one smoke test for T5's static call-screen page: does the app
actually serve it, at the path the page's own WebSocket URL logic
depends on (same-origin `window.location.host`)? A real browser
exercising Web Speech API/microphone/speaker is not something this
environment can automate — see the M5 wrap-up note on that limitation.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from dispatch.api.main import create_app

pytestmark = pytest.mark.asyncio


@pytest.fixture
def app() -> FastAPI:
    built = create_app()
    built.state.engine = None
    return built


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_call_screen_is_served_and_mentions_the_websocket_path(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/web/call.html")

    assert response.status_code == 200
    assert "/ws/call/" in response.text
