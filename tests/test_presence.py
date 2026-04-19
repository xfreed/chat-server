"""
Presence service tests.

Uses frozen time (unittest.mock.patch) to simulate AFK and offline transitions
without actually waiting 60 seconds.
"""
from __future__ import annotations

import secrets
import time
from unittest.mock import patch

import pytest
from httpx import AsyncClient

from tests.conftest import login, make_user

pytestmark = pytest.mark.asyncio(loop_scope="session")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def _presence_state(user_id: str) -> str:
    from src.presence.service import get_presence
    state = await get_presence(user_id)
    return str(state)


async def _get_user_id(client: AsyncClient, username: str) -> str | None:
    r = await client.get(f"/api/users?username={username}")
    return r.json()["id"] if r.status_code == 200 else None


# ---------------------------------------------------------------------------
# Direct service-level tests (no WS — inject Redis state manually)
# ---------------------------------------------------------------------------

async def test_offline_when_no_tabs(client: AsyncClient):
    """User with no tabs registered is offline."""
    user_id = f"phantom_{secrets.token_hex(8)}"
    state = await _presence_state(user_id)
    assert state == "offline"


async def test_online_when_tab_registered(client: AsyncClient):
    """Registering a tab marks the user as online."""
    from src.presence.service import register_tab, unregister_tab

    user_id = f"online_{secrets.token_hex(6)}"
    tab_id = secrets.token_hex(8)

    await register_tab(user_id, tab_id)
    try:
        state = await _presence_state(user_id)
        assert state == "online"
    finally:
        await unregister_tab(user_id, tab_id)


async def test_afk_after_inactivity(client: AsyncClient):
    """User is AFK when active_until is more than afk_threshold seconds ago."""
    from src.core.config import settings
    from src.core.redis import get_redis
    from src.presence.service import (
        _active_until_key,
        _tab_key,
        _tabs_key,
        register_tab,
        unregister_tab,
    )

    user_id = f"afk_{secrets.token_hex(6)}"
    tab_id = secrets.token_hex(8)

    await register_tab(user_id, tab_id)
    try:
        # Backdate active_until to afk_threshold + 10s ago
        stale_ts = time.time() - settings.afk_threshold - 10
        redis = get_redis()
        await redis.set(_active_until_key(user_id), str(stale_ts))

        state = await _presence_state(user_id)
        assert state == "afk"
    finally:
        await unregister_tab(user_id, tab_id)


async def test_online_after_activity_ping(client: AsyncClient):
    """activity_ping resets AFK state to online."""
    from src.core.config import settings
    from src.core.redis import get_redis
    from src.presence.service import (
        _active_until_key,
        activity_ping,
        register_tab,
        unregister_tab,
    )

    user_id = f"ping_{secrets.token_hex(6)}"
    tab_id = secrets.token_hex(8)

    await register_tab(user_id, tab_id)
    try:
        # Make stale first
        stale_ts = time.time() - settings.afk_threshold - 10
        redis = get_redis()
        await redis.set(_active_until_key(user_id), str(stale_ts))
        assert await _presence_state(user_id) == "afk"

        # Ping activity
        await activity_ping(user_id)
        assert await _presence_state(user_id) == "online"
    finally:
        await unregister_tab(user_id, tab_id)


async def test_offline_after_tab_expires(client: AsyncClient):
    """Presence is offline when all tab keys have expired (simulated by deletion)."""
    from src.core.redis import get_redis
    from src.presence.service import (
        _tab_key,
        _tabs_key,
        register_tab,
    )

    user_id = f"expire_{secrets.token_hex(6)}"
    tab_id = secrets.token_hex(8)

    await register_tab(user_id, tab_id)

    # Simulate tab TTL expiry by deleting the tab key (but leaving the SET entry)
    redis = get_redis()
    await redis.delete(_tab_key(tab_id))

    state = await _presence_state(user_id)
    assert state == "offline"

    # Verify that get_presence also cleaned up the stale SET entry
    remaining = await redis.smembers(_tabs_key(user_id))
    assert tab_id.encode() not in remaining and tab_id not in remaining


async def test_heartbeat_refreshes_tab(client: AsyncClient):
    """heartbeat_tab resets TTL; tab remains alive."""
    from src.core.redis import get_redis
    from src.presence.service import (
        _tab_key,
        heartbeat_tab,
        register_tab,
        unregister_tab,
    )

    user_id = f"hb_{secrets.token_hex(6)}"
    tab_id = secrets.token_hex(8)

    await register_tab(user_id, tab_id)
    try:
        redis = get_redis()
        # Set a very short TTL to simulate near-expiry
        await redis.expire(_tab_key(tab_id), 1)

        await heartbeat_tab(user_id, tab_id)

        # TTL should be reset to tab_ttl (well above 1s)
        ttl = await redis.ttl(_tab_key(tab_id))
        assert ttl > 1, f"Expected TTL > 1 after heartbeat, got {ttl}"

        state = await _presence_state(user_id)
        assert state == "online"
    finally:
        await unregister_tab(user_id, tab_id)


async def test_bulk_presence(client: AsyncClient):
    """get_presence_bulk returns correct states for multiple users at once."""
    from src.presence.service import (
        get_presence_bulk,
        register_tab,
        unregister_tab,
        _active_until_key,
    )
    from src.core.config import settings
    from src.core.redis import get_redis

    uid_online = f"bulk_on_{secrets.token_hex(4)}"
    uid_afk = f"bulk_afk_{secrets.token_hex(4)}"
    uid_offline = f"bulk_off_{secrets.token_hex(4)}"
    tab_on = secrets.token_hex(8)
    tab_afk = secrets.token_hex(8)

    await register_tab(uid_online, tab_on)
    await register_tab(uid_afk, tab_afk)
    # uid_offline has no tab

    redis = get_redis()
    # Backdate afk user's activity
    stale = time.time() - settings.afk_threshold - 10
    await redis.set(_active_until_key(uid_afk), str(stale))

    try:
        result = await get_presence_bulk([uid_online, uid_afk, uid_offline])
        assert str(result[uid_online]) == "online"
        assert str(result[uid_afk]) == "afk"
        assert str(result[uid_offline]) == "offline"
    finally:
        await unregister_tab(uid_online, tab_on)
        await unregister_tab(uid_afk, tab_afk)


# ---------------------------------------------------------------------------
# WS-level presence broadcast (via HTTP connection trigger)
# ---------------------------------------------------------------------------

async def test_presence_broadcast_on_connect(client: AsyncClient):
    """Connecting via WS publishes a presence event to the 'presence' channel."""
    import asyncio
    from httpx import AsyncClient as HClient
    from httpx_ws import aconnect_ws
    from httpx_ws.transport import ASGIWebSocketTransport
    from src.core.redis import get_redis

    creds = await make_user(client)

    # Subscribe to the presence channel directly via Redis
    redis = get_redis()
    pubsub = redis.pubsub()
    await pubsub.subscribe("presence")

    try:
        from src.core.app import app
        async with HClient(
            transport=ASGIWebSocketTransport(app=app), base_url="http://test"
        ) as uc:
            await login(uc, creds)
            async with aconnect_ws("http://test/ws", uc) as ws:
                await asyncio.wait_for(ws.receive_json(), timeout=5)  # hello

                # Drain the presence event
                found = False
                for _ in range(10):
                    msg = await asyncio.wait_for(
                        pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0),
                        timeout=2,
                    )
                    if msg and msg.get("type") == "message":
                        import json
                        data = json.loads(msg["data"])
                        if data.get("state") in ("online", "offline"):
                            found = True
                            break
                assert found, "No presence event published on WS connect"
    finally:
        await pubsub.unsubscribe("presence")
        await pubsub.aclose()
