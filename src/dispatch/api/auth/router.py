"""Login/logout endpoints for the operator dashboard (M9, docs/adr/0017).

Login resolves identity in TWO steps, deliberately:

1. Which tenant does this email belong to? Answered via `user_login_lookup`
   (alembic/versions/ddb96133764a...), a narrow view that's the one
   sanctioned exception to "every query goes through `tenant_session`"
   (see `db/tenant.py`'s docstring) — an actually-unscoped query through
   `dispatch_app` sees ZERO rows under RLS, not every tenant's rows (proved
   by tests/integration/test_rls.py), so there IS no such thing as a plain
   unscoped lookup here. The view exists specifically to make this one
   lookup possible without widening RLS itself.
2. Given that tenant, fetch the real `User` row (password_hash, role, ...)
   through a normal, RLS-enforced `tenant_session`. `password_hash` is
   deliberately never read through the view in step 1 — see the migration's
   docstring for why that distinction matters.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dispatch.api.auth.dependencies import get_current_operator, require_csrf
from dispatch.api.auth.schemas import LoginRequest, LoginResponse, MeResponse
from dispatch.api.auth.security import (
    PLACEHOLDER_PASSWORD_HASH,
    AuthNotConfiguredError,
    SessionClaims,
    create_session_token,
    verify_password,
)
from dispatch.api.dependencies import client_ip, get_rate_limiter, get_session_factory
from dispatch.config import Environment, Settings, get_settings
from dispatch.db.models import User
from dispatch.db.tenant import tenant_session
from dispatch.guardrails.rate_limit import RateLimiter

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=LoginResponse)
async def login(
    request: Request,
    credentials: LoginRequest,
    response: Response,
    settings: Settings = Depends(get_settings),
    session_factory: async_sessionmaker[AsyncSession] | None = Depends(get_session_factory),
    rate_limiter: RateLimiter | None = Depends(get_rate_limiter),
) -> LoginResponse:
    # Checked BEFORE the database-configured check below, deliberately: a
    # client that's already over the limit shouldn't cost us a DB round
    # trip, and tests can prove that ordering without needing a real DB.
    if rate_limiter is not None and not await rate_limiter.allow(f"login:{client_ip(request)}"):
        raise HTTPException(status_code=429, detail="Too many login attempts. Try again shortly.")

    if session_factory is None:
        raise HTTPException(status_code=503, detail="Database is not configured.")

    async with session_factory() as session, session.begin():
        identity = (
            await session.execute(
                text("SELECT user_id, tenant_id FROM user_login_lookup WHERE email = :email"),
                {"email": credentials.email},
            )
        ).one_or_none()

    user: User | None = None
    if identity is not None:
        async with tenant_session(session_factory, identity.tenant_id) as tenant_scoped:
            user = (
                await tenant_scoped.execute(select(User).where(User.id == identity.user_id))
            ).scalar_one_or_none()

    password_hash = user.password_hash if user is not None else PLACEHOLDER_PASSWORD_HASH
    if user is None or not verify_password(credentials.password.get_secret_value(), password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    try:
        token, csrf_token = create_session_token(
            user_id=user.id, tenant_id=user.tenant_id, role=user.role, settings=settings
        )
    except AuthNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    # Browsers refuse to set/send `Secure` cookies over plain HTTP, which
    # would silently break every local-dev login over http://localhost if
    # this were hardcoded True — local dev's dashboard/API pair (both on
    # "localhost", different ports) counts as same-site regardless, so
    # `Lax` always works there. The deployed pair (dashboard on Cloudflare
    # Workers, API behind a Cloudflare Tunnel, docs/adr/0021) are
    # DIFFERENT sites, not just different ports — `Lax` cookies are never
    # sent on a cross-site fetch()/XHR (only on a top-level navigation),
    # so every authenticated call after login would silently look
    # unauthenticated. `SameSite=None` is what actually allows a
    # cross-site fetch to carry the cookie, and the spec requires `Secure`
    # whenever `None` is used — the same `is_production` flag already
    # decides both correctly together.
    is_production = settings.environment == Environment.PRODUCTION
    response.set_cookie(
        key=settings.jwt_cookie_name,
        value=token,
        httponly=True,
        secure=is_production,
        samesite="none" if is_production else "lax",
        max_age=settings.jwt_access_token_minutes * 60,
    )
    return LoginResponse(
        user_id=user.id,
        tenant_id=user.tenant_id,
        role=user.role,
        full_name=user.full_name,
        csrf_token=csrf_token,
    )


@router.get("/me", response_model=MeResponse)
async def me(operator: SessionClaims = Depends(get_current_operator)) -> MeResponse:
    """Lets the dashboard restore session state after a page reload — see
    `MeResponse`'s docstring. Read-only, so no CSRF check: this can't be
    used to do anything on the caller's behalf, only to ask who they are.
    """
    return MeResponse(
        user_id=operator.user_id,
        tenant_id=operator.tenant_id,
        role=operator.role,
        csrf_token=operator.csrf_token,
    )


@router.post("/logout", status_code=204)
async def logout(
    response: Response,
    settings: Settings = Depends(get_settings),
    # `require_csrf` returns None — it's a pure side-effect check (also
    # the source of the approvals-router bug this naming is fixed from;
    # see api/approvals.py). Correct here too, just never wrongly named.
    _csrf_checked: None = Depends(require_csrf),
) -> None:
    # Must mirror login's secure/samesite exactly: a SameSite=None delete
    # directive without Secure is itself rejected by the browser entirely
    # (same spec rule as the cookie it's clearing), which would leave the
    # original session cookie in place instead of logging anyone out.
    is_production = settings.environment == Environment.PRODUCTION
    response.delete_cookie(
        key=settings.jwt_cookie_name,
        secure=is_production,
        samesite="none" if is_production else "lax",
    )
