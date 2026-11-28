"""Integration test for the REAL app factory lifespan — not a manually-set
`app.state.engine`, like the unit tests use. This is what the earlier manual
`curl` smoke test proved by hand; here it's automated so a future change to
`lifespan`'s try/except or to `create_engine()`'s error handling can't
silently break `/health/ready` against the real database without a test
catching it.
"""

from __future__ import annotations

import httpx
import pytest

from dispatch.api.main import create_app, lifespan

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_full_app_lifespan_and_readiness_against_real_database() -> None:
    app = create_app()

    async with lifespan(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}
