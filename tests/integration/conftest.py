"""Integration-only gate: skip cleanly (not a confusing connection error)
when APP_DATABASE_URL isn't set. The `engine`/`session_factory` fixtures
these tests actually use live in tests/conftest.py (shared with
tests/evals/, docs/adr/0016) — this file now holds only the autouse
skip-check, which must stay OUT of the root conftest so it doesn't apply
to unit tests.
"""

from __future__ import annotations

import pytest

from dispatch.config import get_settings


@pytest.fixture(scope="session", autouse=True)
def _require_database_url() -> None:
    if get_settings().app_database_url is None:
        pytest.skip(
            "APP_DATABASE_URL not set — integration tests need a real database, "
            "connected as the least-privilege app role. Set it in .env."
        )
