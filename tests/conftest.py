"""The real engine/session factory, shared by both integration tests AND
evals (M8, docs/adr/0016 — evals need the same real DB access integration
tests do) against whatever APP_DATABASE_URL points to — the
least-privilege role, the same one the running app uses (docs/adr/0005).

Lives at the ROOT of tests/, not tests/integration/, specifically so
tests/evals/ inherits these without duplicating them — pytest fixture
discovery walks up the directory tree from any test file. Deliberately
does NOT include the `_require_database_url` autouse skip-check: that
one stays local to tests/integration/conftest.py and tests/evals/conftest.py
specifically, since an autouse fixture here would wrongly apply to every
unit test too, which must never depend on a database at all.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from dispatch.config import get_settings
from dispatch.db.session import create_engine, create_session_factory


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
