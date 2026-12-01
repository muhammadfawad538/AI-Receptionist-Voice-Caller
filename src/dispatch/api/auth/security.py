"""Password hashing and session-token primitives for the operator dashboard
(M9, docs/adr/0017).

The CSRF token is minted once at login and embedded as a claim INSIDE the
session JWT, rather than issued as a second cookie. A mutating request must
echo it back in a header (`X-CSRF-Token`); the dependency in
`auth/dependencies.py` checks that header against the claim decoded from the
`httpOnly` cookie. An attacker's forged cross-site request carries the
cookie automatically (browsers do that unconditionally) but can't read or
set a custom header on it cross-origin, so it can never reproduce a
matching pair — that's the actual guarantee, not the cookie's `httpOnly`
flag, which only stops XSS from reading the token.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime, timedelta

import bcrypt
import jwt
from pydantic import BaseModel

from dispatch.config import Settings


class AuthNotConfiguredError(Exception):
    """Raised when JWT_SECRET_KEY isn't set. Caught at the API boundary and
    turned into a 503 — same fail-visibly pattern as every other optional
    provider in `config.py`, not a reason to refuse to start the process.
    """


class InvalidSessionTokenError(Exception):
    """The session cookie is missing, malformed, expired, or signed with a
    different key than the one currently configured. Deliberately one
    exception type for all of those: a login page doesn't need to tell a
    caller *which* way their session is invalid, only that it is.
    """


class SessionClaims(BaseModel):
    """What we trust about a request once its cookie has been verified."""

    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: str
    csrf_token: str


# Computed once at import time, never from a real user's password. Used as
# the comparison target when a login's email doesn't match any user, so
# `verify_password` still does a real bcrypt round either way — without
# this, a nonexistent email would 401 measurably faster than a wrong
# password for a real one, which is a timing side-channel an attacker can
# use to enumerate which emails have accounts.
PLACEHOLDER_PASSWORD_HASH = bcrypt.hashpw(b"placeholder", bcrypt.gensalt()).decode("ascii")


def hash_password(password: str) -> str:
    """One-way bcrypt hash, stored in `users.password_hash`. bcrypt's own
    salt (embedded in its output) means two users with the same password
    never produce the same hash — no separate salt column needed.
    """
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))


def _require_jwt_secret(settings: Settings) -> str:
    if settings.jwt_secret_key is None:
        raise AuthNotConfiguredError(
            "JWT_SECRET_KEY is not set. Generate one (e.g. `python -c "
            "'import secrets; print(secrets.token_urlsafe(32))'`) and set it "
            "in .env — see .env.example."
        )
    return settings.jwt_secret_key.get_secret_value()


def create_session_token(
    *, user_id: uuid.UUID, tenant_id: uuid.UUID, role: str, settings: Settings
) -> tuple[str, str]:
    """Returns (jwt, csrf_token). The csrf_token is also embedded in the JWT
    (see module docstring) — returned separately here only because the
    caller needs to hand it to the client in a header/body the browser's
    own cookie jar won't swallow.
    """
    csrf_token = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    claims = {
        "sub": str(user_id),
        "tenant_id": str(tenant_id),
        "role": role,
        "csrf": csrf_token,
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_access_token_minutes),
    }
    token = jwt.encode(claims, _require_jwt_secret(settings), algorithm="HS256")
    return token, csrf_token


def decode_session_token(token: str, settings: Settings) -> SessionClaims:
    try:
        payload = jwt.decode(token, _require_jwt_secret(settings), algorithms=["HS256"])
    except jwt.InvalidTokenError as exc:
        raise InvalidSessionTokenError("Session token is invalid or expired.") from exc

    try:
        return SessionClaims(
            user_id=uuid.UUID(payload["sub"]),
            tenant_id=uuid.UUID(payload["tenant_id"]),
            role=payload["role"],
            csrf_token=payload["csrf"],
        )
    except (KeyError, ValueError) as exc:
        # A token signed with OUR key but missing/malformed claims shouldn't
        # happen from our own `create_session_token` — but trusting the
        # signature alone and skipping shape validation would let a
        # well-signed-but-malformed payload crash deeper in the request
        # instead of failing cleanly here as "invalid session".
        raise InvalidSessionTokenError("Session token payload is malformed.") from exc
