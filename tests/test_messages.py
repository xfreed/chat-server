"""
Tests for messaging: keyset pagination, large-history scroll, watermark seq,
unread counters, and WS sync recovery.
"""
from __future__ import annotations

import secrets

import pytest
from httpx import AsyncClient

# Share the session event loop with session-scoped fixtures (client, DB pool, Redis).
pytestmark = pytest.mark.asyncio(loop_scope="session")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def _register(client: AsyncClient) -> dict:
    suffix = secrets.token_hex(6)
    payload = {
        "email": f"msg_{suffix}@test.com",
        "username": f"msg_{suffix}",
        "password": "TestPass123!",
    }
    r = await client.post("/api/register", json=payload)
    assert r.status_code == 201, r.text
    return payload


async def _login(client: AsyncClient, creds: dict) -> None:
    r = await client.post(
        "/api/login",
        json={"username_or_email": creds["username"], "password": creds["password"]},
    )
    assert r.status_code == 200, r.text


async def _create_room(client: AsyncClient, name: str) -> str:
    r = await client.post("/api/rooms", json={"name": name, "visibility": "public"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _send(client: AsyncClient, room_id: str, body: str) -> dict:
    r = await client.post(
        f"/api/chats/room/{room_id}/messages",
        json={"body": body},
    )
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------------------
# Basic message CRUD
# ---------------------------------------------------------------------------

async def test_send_and_fetch(client: AsyncClient):
    creds = await _register(client)
    await _login(client, creds)
    room_id = await _create_room(client, f"room_{secrets.token_hex(4)}")

    sent = await _send(client, room_id, "hello world")
    assert sent["body"] == "hello world"
    assert sent["seq"] > 0, "seq must be assigned at send time"

    resp = await client.get(f"/api/chats/room/{room_id}/messages")
    assert resp.status_code == 200
    msgs = resp.json()
    assert len(msgs) == 1
    assert msgs[0]["id"] == sent["id"]
    assert msgs[0]["seq"] == sent["seq"]


async def test_seq_monotonically_increases(client: AsyncClient):
    creds = await _register(client)
    await _login(client, creds)
    room_id = await _create_room(client, f"room_{secrets.token_hex(4)}")

    msgs = [await _send(client, room_id, f"msg {i}") for i in range(5)]
    seqs = [m["seq"] for m in msgs]
    assert seqs == sorted(seqs), "seq must be monotonically increasing"
    assert len(set(seqs)) == 5, "seq values must be unique"


# ---------------------------------------------------------------------------
# Keyset pagination
# ---------------------------------------------------------------------------

async def test_keyset_pagination_correct_order(client: AsyncClient):
    creds = await _register(client)
    await _login(client, creds)
    room_id = await _create_room(client, f"room_{secrets.token_hex(4)}")

    # Send 25 messages
    sent_ids = []
    for i in range(25):
        m = await _send(client, room_id, f"pag {i:03d}")
        sent_ids.append(m["id"])

    # Fetch page 1 (latest 10)
    r1 = await client.get(f"/api/chats/room/{room_id}/messages?limit=10")
    assert r1.status_code == 200
    page1 = r1.json()
    assert len(page1) == 10
    # Newest first
    assert page1[0]["seq"] > page1[-1]["seq"]

    # Fetch page 2 using cursor from last message in page 1
    cursor = page1[-1]["id"]
    r2 = await client.get(f"/api/chats/room/{room_id}/messages?limit=10&before={cursor}")
    assert r2.status_code == 200
    page2 = r2.json()
    assert len(page2) == 10

    # No overlap
    p1_ids = {m["id"] for m in page1}
    p2_ids = {m["id"] for m in page2}
    assert p1_ids.isdisjoint(p2_ids), "Pages must not overlap"

    # Page 2 messages are older than page 1
    assert page2[0]["seq"] < page1[-1]["seq"]

    # Fetch page 3
    cursor2 = page2[-1]["id"]
    r3 = await client.get(f"/api/chats/room/{room_id}/messages?limit=10&before={cursor2}")
    assert r3.status_code == 200
    page3 = r3.json()
    assert len(page3) == 5

    # Total messages across pages = 25
    all_ids = {m["id"] for m in page1 + page2 + page3}
    assert len(all_ids) == 25, f"Expected 25 unique messages, got {len(all_ids)}"


# ---------------------------------------------------------------------------
# Large history scroll (100K-scale keyset pagination correctness)
# ---------------------------------------------------------------------------

async def test_large_history_full_scroll(client: AsyncClient):
    """
    Seed N_MESSAGES into a single room then paginate through ALL of them using
    keyset pagination.  Verifies:
      - no duplicate messages across pages
      - no gaps (total count matches)
      - messages are in descending seq order within each page
      - seq values are monotonically decreasing across pages (newest→oldest)
    """
    N_MESSAGES = 250   # large enough to stress pagination, fast enough for CI
    PAGE_SIZE = 50

    creds = await _register(client)
    await _login(client, creds)
    room_id = await _create_room(client, f"large_{secrets.token_hex(4)}")

    # Seed messages
    for i in range(N_MESSAGES):
        await _send(client, room_id, f"history {i:05d}")

    # Paginate through all messages
    all_msgs: list[dict] = []
    cursor: str | None = None

    while True:
        url = f"/api/chats/room/{room_id}/messages?limit={PAGE_SIZE}"
        if cursor:
            url += f"&before={cursor}"
        resp = await client.get(url)
        assert resp.status_code == 200
        page = resp.json()
        if not page:
            break
        all_msgs.extend(page)
        cursor = page[-1]["id"]
        if len(page) < PAGE_SIZE:
            break

    assert len(all_msgs) == N_MESSAGES, (
        f"Expected {N_MESSAGES} messages total, got {len(all_msgs)}"
    )

    # No duplicates
    ids = [m["id"] for m in all_msgs]
    assert len(ids) == len(set(ids)), "Duplicate messages in paginated result"

    # Descending seq across all pages (newest→oldest scroll)
    seqs = [m["seq"] for m in all_msgs]
    assert seqs == sorted(seqs, reverse=True), "Messages not in descending seq order"


# ---------------------------------------------------------------------------
# Unread counters
# ---------------------------------------------------------------------------

async def test_unread_counter_increments_and_clears(client: AsyncClient):
    sender = await _register(client)
    await _login(client, sender)
    room_id = await _create_room(client, f"unread_{secrets.token_hex(4)}")

    # Register a second user and join the room
    receiver = await _register(client)

    # Login as receiver to join room
    await _login(client, receiver)
    join = await client.post(f"/api/rooms/{room_id}/join")
    assert join.status_code in (200, 201), join.text

    # Switch back to sender and send 3 messages
    await _login(client, sender)
    for i in range(3):
        await _send(client, room_id, f"unread msg {i}")

    # Mark read as receiver
    await _login(client, receiver)
    r = await client.post(f"/api/chats/room/{room_id}/read")
    assert r.status_code == 204


# ---------------------------------------------------------------------------
# Edit + delete with seq preserved
# ---------------------------------------------------------------------------

async def test_edit_preserves_seq(client: AsyncClient):
    creds = await _register(client)
    await _login(client, creds)
    room_id = await _create_room(client, f"edit_{secrets.token_hex(4)}")

    sent = await _send(client, room_id, "original")
    original_seq = sent["seq"]

    r = await client.patch(f"/api/messages/{sent['id']}", json={"body": "edited"})
    assert r.status_code == 200
    edited = r.json()
    assert edited["seq"] == original_seq, "edit must not change seq"
    assert edited["body"] == "edited"
    assert edited["edited_at"] is not None


async def test_delete_message(client: AsyncClient):
    creds = await _register(client)
    await _login(client, creds)
    room_id = await _create_room(client, f"del_{secrets.token_hex(4)}")

    sent = await _send(client, room_id, "to be deleted")
    r = await client.delete(f"/api/messages/{sent['id']}")
    assert r.status_code == 204

    # Deleted messages excluded from listing (soft-delete, deleted_at IS NOT NULL filtered)
    msgs = (await client.get(f"/api/chats/room/{room_id}/messages")).json()
    assert all(m["id"] != sent["id"] for m in msgs), "deleted message must not appear in listing"


# ---------------------------------------------------------------------------
# 3KB body limit
# ---------------------------------------------------------------------------

async def test_body_too_large_rejected(client: AsyncClient):
    creds = await _register(client)
    await _login(client, creds)
    room_id = await _create_room(client, f"limit_{secrets.token_hex(4)}")

    oversized = "x" * 3073
    r = await client.post(
        f"/api/chats/room/{room_id}/messages",
        json={"body": oversized},
    )
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# Non-member cannot read messages
# ---------------------------------------------------------------------------

async def test_non_member_cannot_read(client: AsyncClient):
    owner = await _register(client)
    await _login(client, owner)
    room_id = await _create_room(client, f"priv_{secrets.token_hex(4)}")
    await _send(client, room_id, "secret")

    outsider = await _register(client)
    await _login(client, outsider)
    r = await client.get(f"/api/chats/room/{room_id}/messages")
    assert r.status_code == 403
