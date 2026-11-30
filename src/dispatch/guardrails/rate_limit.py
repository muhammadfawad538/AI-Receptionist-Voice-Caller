"""Per-tenant rate limiting via Upstash Redis's REST API — plain httpx
calls against an already-used dependency, not a new SDK (see
docs/adr/0015). Fixed-window counter, scoped per tenant so one tenant's
spike or abuse can't exhaust the shared free-tier LLM budget every other
tenant depends on (see the M7 learning-log entry).

Fails OPEN — allows the request, logs a warning — if Upstash isn't
configured or the call itself fails. A rate limiter that can take the
whole system down when IT has a problem is a worse trade than
occasionally under-limiting; this mirrors how every optional provider
in `config.py` degrades (missing, not crashing).
"""

from __future__ import annotations

import logging
import time

import httpx

from dispatch.config import Settings

logger = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 5.0


class RateLimiter:
    def __init__(self, settings: Settings, *, client: httpx.AsyncClient | None = None) -> None:
        self._settings = settings
        self._client = client or httpx.AsyncClient(timeout=_TIMEOUT_SECONDS)
        self._configured = (
            settings.upstash_redis_rest_url is not None
            and settings.upstash_redis_rest_token is not None
        )

    async def allow(self, tenant_id: str) -> bool:
        """True if this request should proceed."""
        if not self._configured:
            return True

        window = int(time.time()) // self._settings.rate_limit_window_seconds
        key = f"ratelimit:{tenant_id}:{window}"

        try:
            response = await self._client.post(
                f"{self._settings.upstash_redis_rest_url}/pipeline",
                json=[
                    ["INCR", key],
                    ["EXPIRE", key, self._settings.rate_limit_window_seconds],
                ],
                headers={
                    "Authorization": (
                        f"Bearer {self._settings.upstash_redis_rest_token.get_secret_value()}"  # type: ignore[union-attr]
                    )
                },
            )
            response.raise_for_status()
            count = response.json()[0]["result"]
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            logger.warning("rate_limit_check_failed_failing_open", extra={"error": str(exc)})
            return True

        return bool(count <= self._settings.rate_limit_requests_per_window)
