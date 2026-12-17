"""
Lightweight in-memory sliding-window rate limiter for auth and export endpoints.
"""

import time
from collections import defaultdict, deque
from typing import Deque, Dict
from fastapi import HTTPException, Request, status


class SlidingWindowRateLimiter:
    """Thread/async-safe single-process sliding-window rate limiter keyed by client IP."""

    def __init__(
        self, max_requests: int, window_seconds: int, detail: str = "Too many requests. Please try again later."
    ):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.detail = detail
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)

    def __call__(self, request: Request) -> None:
        client_ip = request.client.host if request.client else "unknown"
        now = time.monotonic()
        cutoff = now - self.window_seconds
        bucket = self._hits[client_ip]

        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

        if len(bucket) >= self.max_requests:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=self.detail,
            )

        bucket.append(now)


login_rate_limiter = SlidingWindowRateLimiter(
    max_requests=20,
    window_seconds=60,
    detail="Too many login attempts. Please wait a minute before trying again.",
)
refresh_rate_limiter = SlidingWindowRateLimiter(
    max_requests=60,
    window_seconds=60,
    detail="Too many session refresh requests.",
)
export_rate_limiter = SlidingWindowRateLimiter(
    max_requests=30,
    window_seconds=60,
    detail="Too many report export requests. Please wait a moment.",
)
public_token_rate_limiter = SlidingWindowRateLimiter(
    max_requests=30,
    window_seconds=60,
    detail="Too many requests. Please wait a minute before trying again.",
)
