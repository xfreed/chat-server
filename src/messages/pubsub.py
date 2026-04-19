"""Redis helpers for unread counters and pub/sub event publishing.

Redis key schema:
  unread:{user_id}:{kind}:{chat_id}  — integer counter; kind is "room" or "dm".
                                        TTL 90 days, value capped at 9999.

Pub/sub channels published here:
  room:{room_id}   — room messages and events
  dm:{pair_id}     — DM messages
  presence         — presence state updates (see presence/service.py)
  user:{user_id}   — per-user events (friend requests, bans, etc.)
"""
from __future__ import annotations

import json

from src.core.redis import get_redis

# 90-day TTL: prevents endless growth for accounts that go inactive.
_UNREAD_TTL = 90 * 24 * 3600
# Cap prevents absurd numbers for abandoned accounts that never read.
_UNREAD_CAP = 9999


async def increment_unread(user_id: str, kind: str, chat_id: str) -> None:
    """Increment unread counter for a user in a chat, then cap and refresh TTL."""
    redis = get_redis()
    key = f"unread:{user_id}:{kind}:{chat_id}"
    pipe = redis.pipeline()
    pipe.incr(key)
    pipe.expire(key, _UNREAD_TTL)
    results = await pipe.execute()
    if results[0] > _UNREAD_CAP:
        await redis.set(key, _UNREAD_CAP, ex=_UNREAD_TTL)


async def clear_unread(user_id: str, kind: str, chat_id: str) -> None:
    """Delete the unread counter key (called when the user reads the chat)."""
    redis = get_redis()
    await redis.delete(f"unread:{user_id}:{kind}:{chat_id}")


async def get_unread(user_id: str, kind: str, chat_id: str) -> int:
    """Return the current unread count; 0 if the key is absent."""
    redis = get_redis()
    val = await redis.get(f"unread:{user_id}:{kind}:{chat_id}")
    return int(val) if val else 0


async def publish_event(channel: str, event: dict[str, object]) -> None:
    """Publish a JSON-serialised event to a Redis pub/sub channel."""
    redis = get_redis()
    await redis.publish(channel, json.dumps(event))
