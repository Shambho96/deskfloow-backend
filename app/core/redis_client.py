from decimal import Decimal
import json
import logging
import os
from typing import Any, Optional

logger = logging.getLogger("deskfloow.redis")

try:
    import redis.asyncio as aioredis
except ImportError:  # pragma: no cover - graceful fallback if redis is not installed
    aioredis = None  # type: ignore[assignment]

_redis_client: Optional[Any] = None
_redis_url_cached: Optional[str] = None


def get_redis_client() -> Optional[Any]:
    """
    Returns a lazy singleton async Redis client when REDIS_URL is configured,
    or None if unset / redis package unavailable.
    """
    global _redis_client, _redis_url_cached

    if aioredis is None:
        return None

    url = (os.getenv("REDIS_URL") or "").strip()
    if not url:
        return None

    if _redis_client is not None and _redis_url_cached == url:
        return _redis_client

    _redis_url_cached = url
    _redis_client = aioredis.from_url(
        url,
        encoding="utf-8",
        decode_responses=True,
        socket_timeout=0.5,
        socket_connect_timeout=0.5,
        retry_on_timeout=False,
        health_check_interval=30,
    )
    return _redis_client


async def cache_get_str(key: str) -> Optional[str]:
    client = get_redis_client()
    if client is None:
        return None
    try:
        return await client.get(key)
    except Exception as exc:
        logger.debug("Redis GET failed for %s: %s", key, exc)
        return None


async def cache_set_str(key: str, value: str, ttl_seconds: int) -> None:
    client = get_redis_client()
    if client is None:
        return
    try:
        await client.set(key, value, ex=max(1, int(ttl_seconds)))
    except Exception as exc:
        logger.debug("Redis SET failed for %s: %s", key, exc)


async def cache_get_json(key: str) -> Optional[Any]:
    raw = await cache_get_str(key)
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


async def cache_set_json(key: str, value: Any, ttl_seconds: int) -> None:
    try:
        serialized = json.dumps(
            value,
            default=lambda o: float(o) if isinstance(o, Decimal) else str(o),
        )
    except Exception as exc:
        logger.debug("Redis JSON serialize failed for %s: %s", key, exc)
        return
    await cache_set_str(key, serialized, ttl_seconds)


async def cache_delete(*keys: str) -> None:
    client = get_redis_client()
    if client is None or not keys:
        return
    try:
        await client.delete(*keys)
    except Exception as exc:
        logger.debug("Redis DELETE failed for %s: %s", keys, exc)


async def cache_delete_pattern(pattern: str) -> None:
    client = get_redis_client()
    if client is None:
        return
    try:
        batch: list[str] = []
        async for key in client.scan_iter(match=pattern, count=100):
            batch.append(key)
            if len(batch) >= 100:
                await client.delete(*batch)
                batch.clear()
        if batch:
            await client.delete(*batch)
    except Exception as exc:
        logger.debug("Redis pattern delete failed for %s: %s", pattern, exc)


async def redis_incr_window(key: str, window_seconds: int) -> Optional[int]:
    """
    Atomically increments a rate-limit counter and sets TTL on first hit.
    Returns the new count, or None if Redis is unavailable.
    """
    client = get_redis_client()
    if client is None:
        return None
    try:
        count = await client.incr(key)
        if count == 1:
            await client.expire(key, max(1, int(window_seconds)))
        return int(count)
    except Exception as exc:
        logger.debug("Redis INCR failed for %s: %s", key, exc)
        return None


USER_ACTIVE_TTL_SECONDS = 300


def user_active_key(user_id: Any) -> str:
    return f"user:active:{user_id}"


async def invalidate_user_active_cache(user_id: Any) -> None:
    await cache_delete(user_active_key(user_id))


async def is_user_active_cached(user_id: Any, db_session_factory: Any, user_model: Any) -> bool:
    """Checks Redis cache for user.is_active before querying PostgreSQL."""
    key = user_active_key(user_id)
    cached = await cache_get_str(key)
    if cached is not None:
        return cached == "1"

    from sqlalchemy import select

    async with db_session_factory() as db:
        result = await db.execute(select(user_model.is_active).where(user_model.id == user_id))
        is_active = result.scalar_one_or_none()

    active_bool = is_active is True
    await cache_set_str(key, "1" if active_bool else "0", USER_ACTIVE_TTL_SECONDS)
    return active_bool


async def close_redis_client() -> None:
    global _redis_client, _redis_url_cached
    if _redis_client is not None:
        try:
            await _redis_client.aclose()
        except Exception:
            pass
        _redis_client = None
        _redis_url_cached = None
