"""Unit tests for the DB session module: URL normalization and fail-fast
behavior when no database is configured. No real Postgres connection is
made here — that's covered by integration tests once a live DB exists.
"""

from __future__ import annotations

import socket

import pytest

import dispatch.db.session as session_module
from dispatch.config import Settings
from dispatch.db.session import (
    create_engine,
    create_migrations_engine,
    normalize_database_url,
    prefer_ipv4_dns,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Bare "postgres://" (what some providers, e.g. Heroku-style, give you)
        (
            "postgres://user:pw@host/db",
            "postgresql+asyncpg://user:pw@host/db",
        ),
        # "postgresql://" (what Neon gives you)
        (
            "postgresql://user:pw@host/db",
            "postgresql+asyncpg://user:pw@host/db",
        ),
        # Neon's real shape: sslmode + channel_binding query params, which
        # asyncpg's connect() doesn't understand and must be stripped.
        (
            "postgresql://user:pw@host/db?sslmode=require&channel_binding=require",
            "postgresql+asyncpg://user:pw@host/db",
        ),
        # A query param asyncpg *does* understand must survive unchanged.
        (
            "postgresql://user:pw@host/db?sslmode=require&application_name=dispatch",
            "postgresql+asyncpg://user:pw@host/db?application_name=dispatch",
        ),
    ],
)
def test_normalize_database_url(raw: str, expected: str) -> None:
    assert normalize_database_url(raw) == expected


def test_create_engine_without_app_database_url_raises_clear_error() -> None:
    """A missing APP_DATABASE_URL must fail fast with an actionable message —
    `create_engine` is the APP's (least-privilege) engine, deliberately
    separate from `create_migrations_engine`. See docs/adr/0005.
    """
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.app_database_url is None

    with pytest.raises(ValueError, match="APP_DATABASE_URL is not set"):
        create_engine(settings)


def test_create_migrations_engine_without_database_url_raises_clear_error() -> None:
    """A missing DATABASE_URL (the owner/migrations connection) must also
    fail fast, independently of APP_DATABASE_URL.
    """
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.database_url is None

    with pytest.raises(ValueError, match="DATABASE_URL is not set"):
        create_migrations_engine(settings)


def test_prefer_ipv4_dns_forces_af_inet(monkeypatch: pytest.MonkeyPatch) -> None:
    """The patched getaddrinfo must always request AF_INET, regardless of what
    family the caller asked for — that's the whole point of the workaround.
    """
    monkeypatch.setattr(session_module._dns_patch_state, "patched", False)
    calls: list[int] = []
    original = socket.getaddrinfo

    def fake_getaddrinfo(
        host: object, port: object, family: int = 0, *args: object, **kwargs: object
    ) -> list[object]:
        calls.append(family)
        return []

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    try:
        prefer_ipv4_dns()
        socket.getaddrinfo("example.com", 443, socket.AF_UNSPEC)
        assert calls == [socket.AF_INET]
    finally:
        socket.getaddrinfo = original


def test_prefer_ipv4_dns_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Calling it twice must not double-wrap getaddrinfo.

    `prefer_ipv4_dns` reassigns `socket.getaddrinfo` directly rather than via
    `monkeypatch.setattr`, so monkeypatch won't auto-restore it — we must
    restore it ourselves, or this patch leaks into every test that runs
    after this one in the same process.
    """
    monkeypatch.setattr(session_module._dns_patch_state, "patched", False)
    original = socket.getaddrinfo
    try:
        prefer_ipv4_dns()
        patched_once = socket.getaddrinfo
        prefer_ipv4_dns()
        assert socket.getaddrinfo is patched_once
    finally:
        socket.getaddrinfo = original
