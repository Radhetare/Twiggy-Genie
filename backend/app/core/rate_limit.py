"""Lightweight in-memory sliding-window rate limiter (zero extra dependencies)."""

from __future__ import annotations

import time
from collections import deque

from fastapi import HTTPException, Request, status

from app.core.config import settings

# bucket_key -> deque of monotonic request timestamps
_buckets: dict[str, deque[float]] = {}


def reset_rate_limits() -> None:
    _buckets.clear()


def _client_key(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",", 1)[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def check_rate_limit(
    request: Request,
    *,
    scope: str,
    limit: int,
    window_seconds: float = 60.0,
    subject: str | None = None,
) -> None:
    """Enforce a sliding-window limit and raise HTTP 429 with Retry-After when exceeded."""
    if not settings.rate_limit_enabled or limit <= 0:
        return

    now = time.monotonic()
    cutoff = now - window_seconds
    key = f"{scope}:{subject or _client_key(request)}"

    dq = _buckets.get(key)
    if dq is None:
        dq = deque()
        _buckets[key] = dq

    while dq and dq[0] <= cutoff:
        dq.popleft()

    if len(dq) >= limit:
        retry_after = max(1, int(window_seconds - (now - dq[0])))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Rate limit exceeded for {scope}. Try again in {retry_after}s.",
            headers={"Retry-After": str(retry_after)},
        )

    dq.append(now)
