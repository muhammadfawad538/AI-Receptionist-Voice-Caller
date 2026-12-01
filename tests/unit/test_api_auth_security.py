"""Unit tests for password hashing and session-token primitives (M9,
docs/adr/0017). No database needed — these are pure functions.
"""

from __future__ import annotations

import uuid

import jwt as pyjwt
import pytest

from dispatch.api.auth.security import (
    AuthNotConfiguredError,
    InvalidSessionTokenError,
    create_session_token,
    decode_session_token,
    hash_password,
    verify_password,
)
from dispatch.config import Settings


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {"jwt_secret_key": "unit-test-secret", **overrides}
    return Settings(_env_file=None, **values)  # type: ignore[call-arg,arg-type]


def test_hash_password_round_trips() -> None:
    hashed = hash_password("correct-horse-battery-staple")
    assert verify_password("correct-horse-battery-staple", hashed)


def test_verify_password_rejects_wrong_password() -> None:
    hashed = hash_password("correct-horse-battery-staple")
    assert not verify_password("wrong-password", hashed)


def test_same_password_hashes_differently_each_time() -> None:
    """bcrypt's own per-call salt — two users with the same password must
    never produce the same stored hash.
    """
    assert hash_password("same-password") != hash_password("same-password")


def test_session_token_round_trips_claims() -> None:
    settings = _settings()
    user_id, tenant_id = uuid.uuid4(), uuid.uuid4()

    token, csrf_token = create_session_token(
        user_id=user_id, tenant_id=tenant_id, role="operator", settings=settings
    )
    claims = decode_session_token(token, settings)

    assert claims.user_id == user_id
    assert claims.tenant_id == tenant_id
    assert claims.role == "operator"
    assert claims.csrf_token == csrf_token


def test_decode_rejects_token_signed_with_a_different_secret() -> None:
    issuing_settings = _settings(jwt_secret_key="secret-a")
    verifying_settings = _settings(jwt_secret_key="secret-b")
    token, _ = create_session_token(
        user_id=uuid.uuid4(), tenant_id=uuid.uuid4(), role="operator", settings=issuing_settings
    )

    with pytest.raises(InvalidSessionTokenError):
        decode_session_token(token, verifying_settings)


def test_decode_rejects_expired_token() -> None:
    settings = _settings(jwt_access_token_minutes=-1)  # already expired the instant it's minted
    token, _ = create_session_token(
        user_id=uuid.uuid4(), tenant_id=uuid.uuid4(), role="operator", settings=settings
    )

    with pytest.raises(InvalidSessionTokenError):
        decode_session_token(token, settings)


def test_decode_rejects_malformed_payload_even_with_a_valid_signature() -> None:
    settings = _settings()
    # Signed with the real secret, but missing the claims decode_session_token
    # requires — simulates a token that verifies but was never produced by
    # create_session_token.
    token = pyjwt.encode({"sub": "not-a-uuid"}, "unit-test-secret", algorithm="HS256")

    with pytest.raises(InvalidSessionTokenError):
        decode_session_token(token, settings)


def test_create_session_token_requires_configured_secret() -> None:
    settings = _settings(jwt_secret_key=None)

    with pytest.raises(AuthNotConfiguredError):
        create_session_token(
            user_id=uuid.uuid4(), tenant_id=uuid.uuid4(), role="operator", settings=settings
        )


def test_decode_session_token_requires_configured_secret() -> None:
    settings = _settings(jwt_secret_key=None)

    with pytest.raises(AuthNotConfiguredError):
        decode_session_token("irrelevant", settings)
