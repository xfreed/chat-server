"""
ACL boundary tests.

Covers: room membership guards, room ban, private room invite-only,
DM friendship requirement, user ban, file download ACL,
message edit/delete ownership, admin override.
"""
from __future__ import annotations

import io
import secrets

import pytest
from httpx import AsyncClient

from tests.conftest import create_room, login, make_user, register

pytestmark = pytest.mark.asyncio(loop_scope="session")


# ---------------------------------------------------------------------------
# Room access
# ---------------------------------------------------------------------------

async def test_non_member_cannot_read_room_messages(client: AsyncClient):
    owner = await make_user(client)
    room_id = await create_room(client)
    await client.post(f"/api/chats/room/{room_id}/messages", json={"body": "secret"})

    outsider = await make_user(client)
    r = await client.get(f"/api/chats/room/{room_id}/messages")
    assert r.status_code == 403


async def test_non_member_cannot_send_room_message(client: AsyncClient):
    await make_user(client)
    room_id = await create_room(client)

    await make_user(client)
    r = await client.post(
        f"/api/chats/room/{room_id}/messages", json={"body": "intruder"}
    )
    assert r.status_code == 403


async def test_member_can_read_and_send(client: AsyncClient):
    await make_user(client)
    room_id = await create_room(client)

    member = await make_user(client)
    join = await client.post(f"/api/rooms/{room_id}/join")
    assert join.status_code in (200, 201)

    r = await client.post(
        f"/api/chats/room/{room_id}/messages", json={"body": "hi from member"}
    )
    assert r.status_code == 201

    r2 = await client.get(f"/api/chats/room/{room_id}/messages")
    assert r2.status_code == 200
    assert any(m["body"] == "hi from member" for m in r2.json())


# ---------------------------------------------------------------------------
# Room ban
# ---------------------------------------------------------------------------

async def test_banned_user_cannot_join_room(client: AsyncClient):
    owner_creds = await make_user(client)
    room_id = await create_room(client)

    # Member joins then gets banned
    member_creds = await make_user(client)
    await client.post(f"/api/rooms/{room_id}/join")

    # Get member's user id
    r = await client.get("/api/rooms/mine")  # logged in as member
    # Switch to owner to ban
    await login(client, owner_creds)
    members = (await client.get(f"/api/rooms/{room_id}/members")).json()
    target = next((m for m in members if m["username"] == member_creds["username"]), None)
    assert target is not None, "member not found"
    ban_r = await client.post(
        f"/api/rooms/{room_id}/admin/members/{target['user_id']}/ban"
    )
    assert ban_r.status_code in (200, 201, 204)

    # Member tries to rejoin
    await login(client, member_creds)
    rejoin = await client.post(f"/api/rooms/{room_id}/join")
    assert rejoin.status_code in (403, 409)


async def test_owner_cannot_leave_room(client: AsyncClient):
    await make_user(client)
    room_id = await create_room(client)
    r = await client.post(f"/api/rooms/{room_id}/leave")
    assert r.status_code in (400, 403)


# ---------------------------------------------------------------------------
# Private room: invite-only
# ---------------------------------------------------------------------------

async def test_private_room_requires_invite(client: AsyncClient):
    await make_user(client)
    room_id = await create_room(client, visibility="private")

    await make_user(client)
    r = await client.post(f"/api/rooms/{room_id}/join")
    assert r.status_code in (403, 404)


async def test_private_room_invited_user_can_join(client: AsyncClient):
    owner_creds = await make_user(client)
    room_id = await create_room(client, visibility="private")

    invitee_creds = await make_user(client)

    # Owner sends invite
    await login(client, owner_creds)
    r = await client.post(
        f"/api/rooms/{room_id}/invite",
        json={"username": invitee_creds["username"]},
    )
    assert r.status_code in (200, 201)

    # Invitee joins
    await login(client, invitee_creds)
    r2 = await client.post(f"/api/rooms/{room_id}/join")
    assert r2.status_code in (200, 201)


# ---------------------------------------------------------------------------
# DM: friendship requirement
# ---------------------------------------------------------------------------

async def test_dm_requires_friendship(client: AsyncClient):
    creds_a = await make_user(client)
    creds_b = await register(client)

    # Try to find user B's id
    r = await client.get(f"/api/users?username={creds_b['username']}")
    if r.status_code != 200:
        pytest.skip("User lookup endpoint not available")

    b_id = r.json()["id"]
    r2 = await client.post(f"/api/dm/{b_id}")
    # Should fail because they are not friends
    assert r2.status_code == 403


# ---------------------------------------------------------------------------
# User-to-user ban freezes DM
# ---------------------------------------------------------------------------

async def test_user_ban_blocks_dm(client: AsyncClient):
    creds_a = await make_user(client)
    creds_b = await make_user(client)

    # Lookup user IDs first
    await login(client, creds_a)
    r_aid = await client.get(f"/api/users?username={creds_a['username']}")
    if r_aid.status_code != 200:
        pytest.skip("User lookup endpoint not available")
    a_id = r_aid.json()["id"]

    # A requests friendship with B
    r = await client.post(
        "/api/friends/request", json={"target_username": creds_b["username"]}
    )
    assert r.status_code == 201

    # B accepts (accept endpoint takes requester_id = A's user id)
    await login(client, creds_b)
    await client.post(f"/api/friends/{a_id}/accept")

    # B bans A
    ban_r = await client.post(f"/api/users/{a_id}/ban")
    assert ban_r.status_code in (200, 201, 204)

    # A can no longer open DM with B
    await login(client, creds_a)
    r_b = await client.get(f"/api/users?username={creds_b['username']}")
    if r_b.status_code != 200:
        pytest.skip("User lookup endpoint not available")
    b_id = r_b.json()["id"]
    dm_r = await client.post(f"/api/dm/{b_id}")
    assert dm_r.status_code == 403


# ---------------------------------------------------------------------------
# Message ownership: edit and delete
# ---------------------------------------------------------------------------

async def test_user_cannot_edit_others_message(client: AsyncClient):
    author = await make_user(client)
    room_id = await create_room(client)

    r = await client.post(
        f"/api/chats/room/{room_id}/messages", json={"body": "mine"}
    )
    msg_id = r.json()["id"]

    other = await make_user(client)
    await client.post(f"/api/rooms/{room_id}/join")
    r2 = await client.patch(f"/api/messages/{msg_id}", json={"body": "hacked"})
    assert r2.status_code == 403


async def test_user_cannot_delete_others_message(client: AsyncClient):
    author = await make_user(client)
    room_id = await create_room(client)

    r = await client.post(
        f"/api/chats/room/{room_id}/messages", json={"body": "mine"}
    )
    msg_id = r.json()["id"]

    other = await make_user(client)
    await client.post(f"/api/rooms/{room_id}/join")
    r2 = await client.delete(f"/api/messages/{msg_id}")
    assert r2.status_code == 403


async def test_admin_can_delete_member_message(client: AsyncClient):
    owner_creds = await make_user(client)
    room_id = await create_room(client)

    member_creds = await make_user(client)
    await client.post(f"/api/rooms/{room_id}/join")

    # Member sends message
    r = await client.post(
        f"/api/chats/room/{room_id}/messages", json={"body": "by member"}
    )
    msg_id = r.json()["id"]

    # Owner deletes it
    await login(client, owner_creds)
    r2 = await client.delete(f"/api/messages/{msg_id}")
    assert r2.status_code == 204


# ---------------------------------------------------------------------------
# File download ACL
# ---------------------------------------------------------------------------

async def test_file_download_requires_room_membership(client: AsyncClient):
    uploader_creds = await make_user(client)
    room_id = await create_room(client)

    # Upload a file
    data = b"file content for acl test"
    r = await client.post(
        "/api/uploads",
        files={"file": ("acl_test.txt", io.BytesIO(data), "text/plain")},
    )
    assert r.status_code == 201
    att_id = r.json()["id"]

    # Link to a message so it's no longer orphan
    msg_r = await client.post(
        f"/api/chats/room/{room_id}/messages",
        json={"body": "with file", "attachment_ids": [att_id]},
    )
    assert msg_r.status_code == 201

    # Outsider tries to download
    outsider = await make_user(client)
    dl = await client.get(f"/api/files/{att_id}")
    assert dl.status_code == 403


async def test_file_download_works_for_member(client: AsyncClient):
    await make_user(client)
    room_id = await create_room(client)

    data = b"member file content"
    r = await client.post(
        "/api/uploads",
        files={"file": ("member_file.txt", io.BytesIO(data), "text/plain")},
    )
    att_id = r.json()["id"]

    await client.post(
        f"/api/chats/room/{room_id}/messages",
        json={"body": "with file", "attachment_ids": [att_id]},
    )

    # Same user (member/owner) downloads
    dl = await client.get(f"/api/files/{att_id}")
    assert dl.status_code == 200
    assert dl.content == data


# ---------------------------------------------------------------------------
# Room delete cascade
# ---------------------------------------------------------------------------

async def test_room_delete_removes_messages(client: AsyncClient):
    await make_user(client)
    room_id = await create_room(client)
    await client.post(
        f"/api/chats/room/{room_id}/messages", json={"body": "will be gone"}
    )

    del_r = await client.delete(f"/api/rooms/{room_id}")
    assert del_r.status_code in (200, 204)

    # Room is gone; trying to read should 404 or 403
    r = await client.get(f"/api/chats/room/{room_id}/messages")
    assert r.status_code in (403, 404)


async def test_non_owner_cannot_delete_room(client: AsyncClient):
    owner_creds = await make_user(client)
    room_id = await create_room(client)

    other = await make_user(client)
    await client.post(f"/api/rooms/{room_id}/join")
    r = await client.delete(f"/api/rooms/{room_id}")
    assert r.status_code == 403
