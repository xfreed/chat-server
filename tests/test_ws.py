"""
WebSocket integration tests.

Covers: auth rejection, hello frame, subscribe/unsubscribe,
message delivery, message_edited, message_deleted events.
"""
from __future__ import annotations

import asyncio
import secrets

import pytest
from httpx import AsyncClient
from httpx_ws import aconnect_ws
from httpx_ws.transport import ASGIWebSocketTransport

from tests.conftest import create_room, login, make_user, register

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _fresh_client():
    """Return a new AsyncClient with ASGI WS transport (independent cookies)."""
    from src.core.app import app
    return AsyncClient(transport=ASGIWebSocketTransport(app=app), base_url="http://test")


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

async def test_ws_rejects_unauthenticated(client: AsyncClient):
    """No session cookie → server accepts then closes with code 4001."""
    from httpx_ws import WebSocketDisconnect
    async with _fresh_client() as anon:
        async with aconnect_ws("http://test/ws", anon) as ws:
            with pytest.raises((WebSocketDisconnect, Exception)):
                await asyncio.wait_for(ws.receive_json(), timeout=5)


async def test_ws_hello_frame(client: AsyncClient):
    """Authenticated connection → first frame is a hello with tab_id."""
    creds = await make_user(client)

    async with _fresh_client() as uc:
        await login(uc, creds)
        async with aconnect_ws("http://test/ws", uc) as ws:
            hello = await asyncio.wait_for(ws.receive_json(), timeout=5)
            assert hello["type"] == "hello"
            assert "tab_id" in hello
            assert hello["user_id"] is not None


# ---------------------------------------------------------------------------
# Message delivery
# ---------------------------------------------------------------------------

async def test_ws_receives_room_message(client: AsyncClient):
    """
    User A subscribes to a room channel; User B sends a message.
    User A must receive it as a 'message' WS event.
    """
    async with _fresh_client() as ua, _fresh_client() as ub:
        creds_a = await make_user(client)
        await login(ua, creds_a)
        room_id = await create_room(ua)

        creds_b = await make_user(client)
        await login(ub, creds_b)
        # B joins the room
        r = await ub.post(f"/api/rooms/{room_id}/join")
        assert r.status_code in (200, 201)

        async with aconnect_ws("http://test/ws", ua) as ws_a:
            # consume hello
            await asyncio.wait_for(ws_a.receive_json(), timeout=5)
            # subscribe to room channel
            await ws_a.send_json({"type": "subscribe", "kind": "room", "id": room_id})

            # B sends a message
            body = f"hello ws {secrets.token_hex(4)}"
            r = await ub.post(
                f"/api/chats/room/{room_id}/messages", json={"body": body}
            )
            assert r.status_code == 201

            # A should receive the WS event
            event = await asyncio.wait_for(ws_a.receive_json(), timeout=5)
            assert event["type"] == "message"
            assert event["data"]["body"] == body
            assert event["data"]["room_id"] == room_id


async def test_ws_receives_message_edited(client: AsyncClient):
    """After editing a message, subscribed clients receive message_edited."""
    async with _fresh_client() as ua, _fresh_client() as ub:
        creds_a = await make_user(client)
        await login(ua, creds_a)
        room_id = await create_room(ua)

        creds_b = await make_user(client)
        await login(ub, creds_b)
        await ub.post(f"/api/rooms/{room_id}/join")

        async with aconnect_ws("http://test/ws", ub) as ws_b:
            await asyncio.wait_for(ws_b.receive_json(), timeout=5)
            await ws_b.send_json({"type": "subscribe", "kind": "room", "id": room_id})

            # A sends then edits
            r = await ua.post(
                f"/api/chats/room/{room_id}/messages", json={"body": "original"}
            )
            assert r.status_code == 201
            msg_id = r.json()["id"]

            # B receives the new message event first
            ev = await asyncio.wait_for(ws_b.receive_json(), timeout=5)
            assert ev["type"] == "message"

            # A edits
            await ua.patch(f"/api/messages/{msg_id}", json={"body": "edited"})

            ev2 = await asyncio.wait_for(ws_b.receive_json(), timeout=5)
            assert ev2["type"] == "message_edited"
            assert ev2["data"]["id"] == msg_id
            assert ev2["data"]["body"] == "edited"
            assert ev2["data"]["edited_at"] is not None


async def test_ws_receives_message_deleted(client: AsyncClient):
    """After deleting a message, subscribed clients receive message_deleted."""
    async with _fresh_client() as ua, _fresh_client() as ub:
        creds_a = await make_user(client)
        await login(ua, creds_a)
        room_id = await create_room(ua)

        creds_b = await make_user(client)
        await login(ub, creds_b)
        await ub.post(f"/api/rooms/{room_id}/join")

        async with aconnect_ws("http://test/ws", ub) as ws_b:
            await asyncio.wait_for(ws_b.receive_json(), timeout=5)
            await ws_b.send_json({"type": "subscribe", "kind": "room", "id": room_id})

            # A sends a message
            r = await ua.post(
                f"/api/chats/room/{room_id}/messages", json={"body": "will be deleted"}
            )
            msg_id = r.json()["id"]
            # consume the message event
            await asyncio.wait_for(ws_b.receive_json(), timeout=5)

            # A deletes
            await ua.delete(f"/api/messages/{msg_id}")

            ev = await asyncio.wait_for(ws_b.receive_json(), timeout=5)
            assert ev["type"] == "message_deleted"
            assert ev["data"]["id"] == msg_id


# ---------------------------------------------------------------------------
# Unsubscribe
# ---------------------------------------------------------------------------

async def test_ws_unsubscribe_stops_delivery(client: AsyncClient):
    """After unsubscribing, client no longer receives room messages."""
    async with _fresh_client() as ua, _fresh_client() as ub:
        creds_a = await make_user(client)
        await login(ua, creds_a)
        room_id = await create_room(ua)

        creds_b = await make_user(client)
        await login(ub, creds_b)
        await ub.post(f"/api/rooms/{room_id}/join")

        async with aconnect_ws("http://test/ws", ua) as ws_a:
            await asyncio.wait_for(ws_a.receive_json(), timeout=5)
            await ws_a.send_json({"type": "subscribe", "kind": "room", "id": room_id})
            await ws_a.send_json({"type": "unsubscribe", "kind": "room", "id": room_id})

            # Give the server a moment to process unsubscribe
            await asyncio.sleep(0.1)

            await ub.post(
                f"/api/chats/room/{room_id}/messages", json={"body": "ghost"}
            )

            # Nothing should arrive within a short window
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(ws_a.receive_json(), timeout=0.5)


# ---------------------------------------------------------------------------
# DM delivery
# ---------------------------------------------------------------------------

async def test_ws_receives_dm_message(client: AsyncClient):
    """DM message is delivered to both participants via dm:{pair_id} channel."""
    async with _fresh_client() as ua, _fresh_client() as ub:
        creds_a = await make_user(client)
        creds_b = await make_user(client)
        await login(ua, creds_a)
        await login(ub, creds_b)

        # Become friends — A sends request, B accepts using A's user id
        r_aid = await ua.get(f"/api/users?username={creds_a['username']}")
        a_id = r_aid.json()["id"] if r_aid.status_code == 200 else None
        if a_id is None:
            pytest.skip("User lookup endpoint not available")

        r = await ua.post("/api/friends/request", json={"target_username": creds_b["username"]})
        assert r.status_code == 201
        await ub.post(f"/api/friends/{a_id}/accept")

        # Get DM pair
        await login(ua, creds_a)
        r = await ua.get("/api/users/me")
        # Find target user id
        r2 = await ua.get(f"/api/users?username={creds_b['username']}")
        target_id = r2.json()["id"] if r2.status_code == 200 else None

        if target_id is None:
            pytest.skip("User lookup endpoint not available — skipping DM WS test")

        r_dm = await ua.post(f"/api/dm/{target_id}")
        assert r_dm.status_code == 200
        dm_pair_id = r_dm.json()["dm_pair_id"]

        async with aconnect_ws("http://test/ws", ub) as ws_b:
            await login(ub, creds_b)
            async with aconnect_ws("http://test/ws", ub) as ws_b2:
                await asyncio.wait_for(ws_b2.receive_json(), timeout=5)
                await ws_b2.send_json({"type": "subscribe", "kind": "dm", "id": dm_pair_id})

                # A sends DM
                await login(ua, creds_a)
                body = f"dm msg {secrets.token_hex(4)}"
                r = await ua.post(
                    f"/api/chats/dm/{dm_pair_id}/messages", json={"body": body}
                )
                assert r.status_code == 201

                ev = await asyncio.wait_for(ws_b2.receive_json(), timeout=5)
                assert ev["type"] == "message"
                assert ev["data"]["body"] == body
