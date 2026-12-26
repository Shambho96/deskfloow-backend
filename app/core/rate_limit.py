"""
Distributed Redis rate limiter with automatic in-memory sliding-window fallback.
"""

import ipaddress
import time
from collections import defaultdict, deque
from typing import Deque, Dict
from fastapi import HTTPException, Request, status

from app.core.redis_client import redis_incr_window


def _is_trusted_proxy_ip(ip_str: str) -> bool:
    try:
        ip_obj = ipaddress.ip_address(ip_str)
        return ip_obj.is_private or ip_obj.is_loopback
    except ValueError:
        return False


def _extract_client_ip(request: Request) -> str:
    direct_ip = request.client.host if request.client and request.client.host else "unknown"
    if _is_trusted_proxy_ip(direct_ip):
        xff = (request.headers.get("x-forwarded-for") or "").strip()
        if xff:
            # Walk rightmost-to-leftmost to pick the last hop appended by our trusted proxy (prevents spoofed leftmost XFF)
            hops = [part.strip() for part in xff.split(",") if part.strip()]
            for hop in reversed(hops):
                if not _is_trusted_proxy_ip(hop):
                    return hop
            if hops:
                return hops[-1]
        real_ip = (request.headers.get("x-real-ip") or "").strip()
        if real_ip:
            return real_ip
    return direct_ip


class SlidingWindowRateLimiter:
    """Rate limiter keyed by client IP using Redis INCR+EXPIRE when available, or in-memory deque fallback."""

    def __init__(
        self,
        max_requests: int,
        window_seconds: int,
        detail: str = "Too many requests. Please try again later.",
        scope: str = "default",
    ):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.detail = detail
        self.scope = scope
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)

    async def __call__(self, request: Request) -> None:
        client_ip = _extract_client_ip(request)
        redis_count = await redis_incr_window(f"rl:{self.scope}:{client_ip}", self.window_seconds)
        if redis_count is not None:
            if redis_count > self.max_requests:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=self.detail,
                )
            return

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
    scope="login",
)
refresh_rate_limiter = SlidingWindowRateLimiter(
    max_requests=60,
    window_seconds=60,
    detail="Too many session refresh requests.",
    scope="refresh",
)
export_rate_limiter = SlidingWindowRateLimiter(
    max_requests=30,
    window_seconds=60,
    detail="Too many report export requests. Please wait a moment.",
    scope="export",
)
public_token_rate_limiter = SlidingWindowRateLimiter(
    max_requests=30,
    window_seconds=60,
    detail="Too many requests. Please wait a minute before trying again.",
    scope="public_token",
)
