"""In-memory sliding-window rate limiter keyed by API key ID."""

from __future__ import annotations

import time
from collections import defaultdict, deque

from fastapi import HTTPException, status

_WINDOW_SECONDS = 60.0
_buckets: dict[str, deque[float]] = defaultdict(deque)


def check_rate_limit(api_key_id: str, limit_rpm: int) -> None:
    """Enforce per-API-key requests-per-minute limit."""
    if limit_rpm <= 0:
        return
    now = time.monotonic()
    cutoff = now - _WINDOW_SECONDS
    q = _buckets[api_key_id]
    while q and q[0] < cutoff:
        q.popleft()
    if len(q) >= limit_rpm:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Rate limit exceeded ({limit_rpm} requests/minute).",
            headers={"Retry-After": "60"},
        )
    q.append(now)


def reset_rate_limits() -> None:
    """Clear all rate limit buckets (useful in tests)."""
    _buckets.clear()
