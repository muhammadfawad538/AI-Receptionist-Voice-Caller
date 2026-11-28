"""Liveness vs. readiness: two different questions, two different endpoints.

- `/health/live`: is the process up at all? No I/O. A load balancer or
  orchestrator uses this to decide whether to restart the container —
  it must never depend on the database, or a DB blip would cause a
  restart loop that makes the outage worse, not better.
- `/health/ready`: can this instance actually serve a request right now?
  Does a REAL round-trip to the database, so a Neon cold-start blip (see
  docs/adr/0001) or a genuine outage shows up here, distinctly from the
  process itself being fine.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncEngine

from dispatch.api.dependencies import get_engine
from dispatch.db.session import ping

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/health", tags=["health"])


class LivenessResponse(BaseModel):
    status: str = "ok"


class ReadinessResponse(BaseModel):
    status: str
    database: str


@router.get("/live", response_model=LivenessResponse)
async def liveness() -> LivenessResponse:
    return LivenessResponse()


@router.get("/ready", response_model=None)
async def readiness(
    engine: AsyncEngine | None = Depends(get_engine),
) -> ReadinessResponse | JSONResponse:
    # response_model=None: this route returns either a ReadinessResponse or
    # a raw JSONResponse depending on status, and FastAPI can't build a
    # single Pydantic response_model from that union — the return type
    # annotation is for mypy/readability here, not for FastAPI's schema.
    if engine is None:
        return JSONResponse(
            status_code=503,
            content=ReadinessResponse(status="degraded", database="not_configured").model_dump(),
        )

    try:
        await ping(engine)
    except Exception:
        # Full detail goes server-side, same principle as errors.py — a
        # health check's caller gets "degraded", not a stack trace.
        logger.exception("readiness_db_ping_failed")
        return JSONResponse(
            status_code=503,
            content=ReadinessResponse(status="degraded", database="error").model_dump(),
        )

    return ReadinessResponse(status="ok", database="ok")
