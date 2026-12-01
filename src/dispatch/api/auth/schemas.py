"""Pydantic I/O contracts for the auth router (M9)."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, EmailStr, SecretStr


class LoginRequest(BaseModel):
    email: EmailStr
    # SecretStr so a validation error, a debug log, or `repr()` of this
    # model never renders the plaintext password — same reasoning as every
    # secret in config.py.
    password: SecretStr


class LoginResponse(BaseModel):
    """The session token itself goes only in the `Set-Cookie` header (see
    `router.py`) — never in this body. `csrf_token` has to be here (or
    somewhere else JS can read it) precisely because the cookie is
    `httpOnly` and JS can't read it to echo it back on later requests.
    """

    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: str
    full_name: str | None
    csrf_token: str


class MeResponse(BaseModel):
    """What `GET /auth/me` returns to let the dashboard restore session
    state after a page reload (the csrf_token only ever arrives in
    `LoginResponse`'s body, which JS loses the moment the page reloads,
    even though the httpOnly cookie itself is still perfectly valid).

    Deliberately derived ONLY from the already-verified session JWT, no
    database lookup — same claims `SessionClaims` already carries, so this
    is a pure decode, not a new round trip. No `full_name` here for that
    reason; it isn't one of the JWT's claims.
    """

    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: str
    csrf_token: str
