"""
Presence service.

Redis key schema:
  presence:user:{user_id}:tabs          SET of tab_ids
  presence:tab:{tab_id}                 string "1", TTL 70s
  presence:user:{user_id}:active_until  epoch float (last activity timestamp)

States:
  ONLINE  — ≥1 alive tab AND active_until >= now() - afk_threshold
  AFK     — ≥1 alive tab AND active_until < now() - afk_threshold
  OFFLINE — no alive tabs
"""

from __future__ import annotations

import json
import time
from enum import StrEnum

from src.core.config import settings
from src.core.redis import get_redis

# ---------------------------------------------------------------------------
# Public types
# ---------------------------------------------------------------------------

PRESENCE_CHANNEL = "presence"


class PresenceState(StrEnum):
    online = "online"
    afk = "afk"
    offline = "offline"


# ---------------------------------------------------------------------------
# Key helpers
# ---------------------------------------------------------------------------

def _tabs_key(user_id: str) -> str:
    return f"presence:user:{user_id}:tabs"


def _tab_key(tab_id: str) -> str:
    return f"presence:tab:{tab_id}"


def _active_until_key(user_id: str) -> str:
    return f"presence:user:{user_id}:active_until"


# ---------------------------------------------------------------------------
# Core operations
# ---------------------------------------------------------------------------

async def register_tab(user_id: str, tab_id: str) -> None:
    """Register a new browser tab. Called when a WebSocket connects."""
    redis = get_redis()
    pipe = redis.pipeline()
    pipe.sadd(_tabs_key(user_id), tab_id)
    pipe.set(_tab_key(tab_id), "1", ex=settings.tab_ttl)
    # Seed active_until if not already present so the user starts as online.
    pipe.setnx(_active_until_key(user_id), str(time.time()))
    await pipe.execute()


async def heartbeat_tab(user_id: str, tab_id: str) -> None:
    """Refresh tab TTL. Called every 30 s by the client heartbeat."""
    redis = get_redis()
    pipe = redis.pipeline()
    # Re-add to SET in case the tab SET entry somehow disappeared.
    pipe.sadd(_tabs_key(user_id), tab_id)
    # Reset the per-tab TTL key.
    pipe.set(_tab_key(tab_id), "1", ex=settings.tab_ttl)
    await pipe.execute()


async def activity_ping(user_id: str) -> None:
    """Record user activity (typed, clicked). Clears AFK state."""
    redis = get_redis()
    await redis.set(_active_until_key(user_id), str(time.time()))


async def unregister_tab(user_id: str, tab_id: str) -> None:
    """Explicit tab close (WebSocket disconnect)."""
    redis = get_redis()
    pipe = redis.pipeline()
    pipe.srem(_tabs_key(user_id), tab_id)
    pipe.delete(_tab_key(tab_id))
    await pipe.execute()


async def get_presence(user_id: str) -> PresenceState:
    """Derive current presence state from Redis for a single user."""
    redis = get_redis()

    # 1. Fetch all tab_ids registered for this user.
    tab_ids: list[str] = list(await redis.smembers(_tabs_key(user_id)))  # type: ignore[misc]

    if not tab_ids:
        return PresenceState.offline

    # 2. Check which tab keys are still alive (pipeline for efficiency).
    pipe = redis.pipeline()
    for tab_id in tab_ids:
        pipe.exists(_tab_key(tab_id))
    results: list[int] = await pipe.execute()

    alive: dict[str, bool] = {
        tab_id: bool(exists) for tab_id, exists in zip(tab_ids, results, strict=False)
    }

    # 3. Clean up dead tab IDs from the SET.
    dead_tabs = [tid for tid, is_alive in alive.items() if not is_alive]
    if dead_tabs:
        await redis.srem(_tabs_key(user_id), *dead_tabs)  # type: ignore[misc]

    # 4. If no alive tabs remain, user is offline.
    if not any(alive.values()):
        return PresenceState.offline

    # 5. Check active_until to determine AFK.
    raw = await redis.get(_active_until_key(user_id))
    if raw is None:
        # No activity recorded yet — treat as online (just connected).
        return PresenceState.online

    try:
        active_until = float(raw)
    except ValueError:
        return PresenceState.online

    if active_until < time.time() - settings.afk_threshold:
        return PresenceState.afk

    # 6. At least one alive tab and recent activity.
    return PresenceState.online


async def get_presence_bulk(user_ids: list[str]) -> dict[str, PresenceState]:
    """
    Get presence state for multiple users in one Redis round-trip.

    Strategy:
      - Fetch all tab-SET members in a pipeline.
      - Collect every unique tab_id across all users.
      - Probe all tab keys and all active_until keys in a second pipeline.
      - Derive state per user without further round-trips.
    """
    if not user_ids:
        return {}

    redis = get_redis()

    # --- Phase 1: get tab sets for every user ---
    pipe = redis.pipeline()
    for uid in user_ids:
        pipe.smembers(_tabs_key(uid))
    tab_sets_raw: list[set[str]] = await pipe.execute()

    # user_id -> list[tab_id] (may include stale ones)
    user_tabs: dict[str, list[str]] = {
        uid: list(tabs)
        for uid, tabs in zip(user_ids, tab_sets_raw, strict=False)
    }

    # Collect all unique tab_ids across all users.
    all_tab_ids: list[str] = list({tid for tabs in user_tabs.values() for tid in tabs})

    # --- Phase 2: probe tab keys + active_until keys ---
    pipe = redis.pipeline()
    for tab_id in all_tab_ids:
        pipe.exists(_tab_key(tab_id))
    for uid in user_ids:
        pipe.get(_active_until_key(uid))
    results = await pipe.execute()

    # Split results back into tab-liveness and active_until sections.
    n_tabs = len(all_tab_ids)
    tab_alive: dict[str, bool] = {
        tab_id: bool(results[i])
        for i, tab_id in enumerate(all_tab_ids)
    }
    active_until_values: list[str | None] = results[n_tabs:]

    # --- Phase 3: clean up dead tabs (fire-and-forget pipeline) ---
    clean_pipe = redis.pipeline()
    needs_clean = False
    for uid, tabs in user_tabs.items():
        dead = [tid for tid in tabs if not tab_alive.get(tid, False)]
        if dead:
            clean_pipe.srem(_tabs_key(uid), *dead)
            needs_clean = True
    if needs_clean:
        await clean_pipe.execute()

    # --- Phase 4: derive state per user ---
    now = time.time()
    output: dict[str, PresenceState] = {}

    for uid, raw_active_until in zip(user_ids, active_until_values, strict=False):
        tabs = user_tabs[uid]
        alive_tabs = [tid for tid in tabs if tab_alive.get(tid, False)]

        if not alive_tabs:
            output[uid] = PresenceState.offline
            continue

        # Determine AFK.
        if raw_active_until is None:
            output[uid] = PresenceState.online
            continue

        try:
            active_ts = float(raw_active_until)
        except ValueError:
            output[uid] = PresenceState.online
            continue

        if active_ts < now - settings.afk_threshold:
            output[uid] = PresenceState.afk
        else:
            output[uid] = PresenceState.online

    return output


async def broadcast_presence_update(user_id: str, state: PresenceState) -> None:
    """Publish a presence change to the Redis pub/sub channel 'presence'."""
    redis = get_redis()
    payload = json.dumps({"user_id": user_id, "state": state.value})
    await redis.publish(PRESENCE_CHANNEL, payload)
