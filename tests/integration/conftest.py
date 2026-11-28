"""Fixtures shared by integration tests: a real engine/session factory
against whatever APP_DATABASE_URL points to — the least-privilege role,
the same one the running app uses (see docs/adr/0005). These tests are
excluded from CI's default run (see .github/workflows/ci.yml's
`-m "not integration"`) and are meant to run locally against the real
Neon instance.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from dispatch.config import get_settings
from dispatch.db.session import create_engine, create_session_factory


@pytest.fixture(scope="session", autouse=True)
def _require_database_url() -> None:
    if get_settings().app_database_url is None:
        pytest.skip(
            "APP_DATABASE_URL not set — integration tests need a real database, "
            "connected as the least-privilege app role. Set it in .env."
        )


@pytest_asyncio.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    eng = create_engine(get_settings())
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest.fixture
def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return create_session_factory(engine)
