"""
WebSocket connection manager and Redis pub/sub listener.

Each Uvicorn worker holds its own in-process ConnectionManager.
Cross-worker fan-out is handled by publishing to Redis pub/sub channels
(room:{id}, dm:{pair_id}, presence, user:{id}).
The redis_pubsub_listener background task receives every message published on
those channels and forwards them to locally connected WebSocket clients that
have subscribed to the matching channel.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections import defaultdict

from fastapi import WebSocket

logger = logging.getLogger(__name__)


class ConnectionManager:
    """In-process registry of WebSocket connections and their channel subscriptions."""

    def __init__(self) -> None:
        # user_id -> set of WebSocket connections owned by that user
        self._user_connections: dict[str, set[WebSocket]] = defaultdict(set)
        # websocket -> set of channel strings this socket has subscribed to
        self._subscriptions: dict[WebSocket, set[str]] = defaultdict(set)
        # channel -> set of WebSocket connections subscribed to that channel
        self._channel_subscribers: dict[str, set[WebSocket]] = defaultdict(set)
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------

    async def connect(self, ws: WebSocket, user_id: str) -> None:
        """Register a newly accepted WebSocket under the given user."""
        async with self._lock:
            self._user_connections[user_id].add(ws)

    async def disconnect(self, ws: WebSocket, user_id: str) -> None:
        """Remove a WebSocket from all registries (called on disconnect)."""
        async with self._lock:
            self._user_connections[user_id].discard(ws)
            if not self._user_connections[user_id]:
                del self._user_connections[user_id]
            channels = self._subscriptions.pop(ws, set())
            for ch in channels:
                self._channel_subscribers[ch].discard(ws)
                if not self._channel_subscribers[ch]:
                    del self._channel_subscribers[ch]

    # ------------------------------------------------------------------
    # Channel subscriptions
    # ------------------------------------------------------------------

    async def subscribe(self, ws: WebSocket, channel: str) -> None:
        """Subscribe a WebSocket to a pub/sub channel."""
        async with self._lock:
            self._subscriptions[ws].add(channel)
            self._channel_subscribers[channel].add(ws)

    async def unsubscribe(self, ws: WebSocket, channel: str) -> None:
        """Unsubscribe a WebSocket from a pub/sub channel."""
        async with self._lock:
            self._subscriptions[ws].discard(channel)
            self._channel_subscribers[channel].discard(ws)
            if not self._channel_subscribers[channel]:
                del self._channel_subscribers[channel]

    # ------------------------------------------------------------------
    # Message delivery
    # ------------------------------------------------------------------

    async def broadcast_to_channel(self, channel: str, message: dict[str, object]) -> None:
        """
        Send *message* to every locally connected WebSocket subscribed to
        *channel*.  Dead sockets are cleaned up after the send loop.
        """
        text = json.dumps(message)
        async with self._lock:
            sockets = set(self._channel_subscribers.get(channel, set()))

        dead: list[WebSocket] = []
        for ws in sockets:
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)

        if dead:
            async with self._lock:
                for ws in dead:
                    self._channel_subscribers[channel].discard(ws)

    async def send_to_user(self, user_id: str, message: dict[str, object]) -> None:
        """
        Send *message* directly to every WebSocket connection belonging to
        *user_id* in this worker (e.g. for user-scoped server-push events).
        """
        text = json.dumps(message)
        async with self._lock:
            sockets = set(self._user_connections.get(user_id, set()))

        for ws in sockets:
            with contextlib.suppress(Exception):
                await ws.send_text(text)


# ---------------------------------------------------------------------------
# Module-level singleton — one manager per worker process
# ---------------------------------------------------------------------------

manager = ConnectionManager()


# ---------------------------------------------------------------------------
# Redis pub/sub listener
# ---------------------------------------------------------------------------

async def redis_pubsub_listener(mgr: ConnectionManager) -> None:
    """
    Long-running background task (one per worker) that pattern-subscribes to
    all chat channels on Redis and fans out arriving messages to the local
    WebSocket connections that have subscribed to the matching channel.

    Channels:
      room:{room_id}     — room chat messages and room events
      dm:{pair_id}       — DM messages
      presence           — presence state updates (broadcast globally)
      user:{user_id}     — per-user events (friend requests, bans, etc.)
    """
    from redis.asyncio import from_url

    from src.core.config import settings

    # Use a dedicated Redis connection; pub/sub blocks the connection.
    redis_sub = await from_url(settings.redis_url, decode_responses=True)
    pubsub = redis_sub.pubsub()

    # psubscribe covers all channel patterns in one call.
    await pubsub.psubscribe("room:*", "dm:*", "presence", "user:*")
    logger.info("Redis pub/sub listener started")

    try:
        async for raw in pubsub.listen():
            msg_type: str = raw.get("type", "")
            if msg_type not in ("message", "pmessage"):
                # subscribe/psubscribe confirmation frames — skip
                continue

            # For pmessage the actual channel is in raw["channel"];
            # raw["pattern"] holds the glob that matched.
            actual_channel: str = raw.get("channel") or ""
            if not actual_channel:
                continue

            try:
                data: dict[str, object] = json.loads(raw["data"])
            except (json.JSONDecodeError, TypeError, KeyError):
                continue

            await mgr.broadcast_to_channel(actual_channel, data)

    except asyncio.CancelledError:
        logger.info("Redis pub/sub listener cancelled — shutting down")
    except Exception:
        logger.exception("Unexpected error in Redis pub/sub listener")
    finally:
        with contextlib.suppress(Exception):
            await pubsub.punsubscribe()
        with contextlib.suppress(Exception):
            await redis_sub.aclose()
        logger.info("Redis pub/sub listener stopped")
