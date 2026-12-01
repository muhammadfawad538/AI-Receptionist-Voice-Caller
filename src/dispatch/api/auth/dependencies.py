"""FastAPI dependencies for operator-authenticated routes (M9).

`get_current_operator` is what T3 (approval decisions) and T4 (call history)
depend on to get a verified, tenant-scoped identity. `require_csrf` is a
second, separate dependency — deliberately not folded into
`get_current_operator` — because GET requests (e.g. listing pending
approvals) need identity but never need CSRF protection; only the
state-changing routes should pay for that check.
"""

from __future__ import annotations

import hmac

from fastapi import Depends, HTTPException, Request

from dispatch.api.auth.security import (
    AuthNotConfiguredError,
    InvalidSessionTokenError,
    SessionClaims,
    decode_session_token,
)
from dispatch.config import Settings, get_settings


def get_current_operator(
    request: Request, settings: Settings = Depends(get_settings)
) -> SessionClaims:
    token = request.cookies.get(settings.jwt_cookie_name)
    if token is None:
        raise HTTPException(status_code=401, detail="Not authenticated.")

    try:
        return decode_session_token(token, settings)
    except AuthNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except InvalidSessionTokenError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


def require_csrf(request: Request, operator: SessionClaims = Depends(get_current_operator)) -> None:
    """Apply to every state-changing route behind `get_current_operator`
    (logout, approval decisions, ...). Compares the header against the
    token embedded in the already-verified session JWT — see
    `security.py`'s module docstring for why a forged cross-site request
    can never reproduce a matching pair.
    """
    header_token = request.headers.get("X-CSRF-Token")
    if header_token is None or not hmac.compare_digest(header_token, operator.csrf_token):
        raise HTTPException(status_code=403, detail="Missing or invalid CSRF token.")
