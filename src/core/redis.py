"""Redis client singleton, initialised during app lifespan startup.

A single shared connection is used for all normal operations (sessions,
unread counters, presence, pub/sub publishing).  The WebSocket pub/sub
listener (ws/manager.py) opens its own dedicated connection because the
Redis pub/sub protocol blocks the connection while subscribed.
"""
from redis.asyncio import Redis, from_url

from src.core.config import settings

_redis: Redis | None = None


def get_redis() -> Redis:
    if _redis is None:
        raise RuntimeError("Redis not initialised")
    return _redis


async def init_redis() -> Redis:
    global _redis
    _redis = await from_url(settings.redis_url, decode_responses=True)
    return _redis


async def close_redis() -> None:
    global _redis
    if _redis is not None:
        await _redis.aclose()
        _redis = None
