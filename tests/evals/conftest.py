"""Eval-only gate: skip cleanly when APP_DATABASE_URL isn't set. Same
reasoning as tests/integration/conftest.py's identical fixture — evals
hit the real DB (hybrid_search, the real call graph) and must not run
against a database that was never configured, but this check must stay
OUT of the root conftest so it doesn't apply to unit tests.
"""

from __future__ import annotations

import pytest

from dispatch.config import get_settings


@pytest.fixture(scope="session", autouse=True)
def _require_database_url() -> None:
    if get_settings().app_database_url is None:
        pytest.skip(
            "APP_DATABASE_URL not set — evals need a real database, connected "
            "as the least-privilege app role. Set it in .env."
        )
