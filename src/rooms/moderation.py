"""Room moderation: invitations, member bans, role management, and list helpers.

Depends on helper functions in rooms.service (get_room_or_404, require_admin_or_owner,
etc.) to enforce membership and role checks before making changes.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.room import Room, RoomBan, RoomInvitation, RoomMember
from src.models.user import User
from src.rooms.service import get_user_by_username, require_admin_or_owner, require_owner

# ---------------------------------------------------------------------------
# Invitation
# ---------------------------------------------------------------------------


async def invite_user(
    db: AsyncSession,
    *,
    room: Room,
    actor: User,
    username: str,
) -> RoomInvitation:
    """Invite a user by username to a room; actor must be admin or owner."""
    await require_admin_or_owner(db, room.id, actor.id)

    target_user = await get_user_by_username(db, username)

    # Cannot invite someone already in the room
    existing = await db.execute(
        select(RoomMember).where(
            RoomMember.room_id == room.id,
            RoomMember.user_id == target_user.id,
        )
    )
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="User is already a member")

    # Cannot invite someone who is banned
    ban_check = await db.execute(
        select(RoomBan).where(
            RoomBan.room_id == room.id,
            RoomBan.user_id == target_user.id,
        )
    )
    if ban_check.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="User is banned from this room")

    # Deduplicate: reject if a pending invitation already exists
    existing_inv = await db.execute(
        select(RoomInvitation).where(
            RoomInvitation.room_id == room.id,
            RoomInvitation.invited_user_id == target_user.id,
            RoomInvitation.accepted_at.is_(None),
        )
    )
    if existing_inv.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="Invitation already pending")

    invitation = RoomInvitation(
        id=uuid.uuid4(),
        room_id=room.id,
        invited_user_id=target_user.id,
        invited_by=actor.id,
        created_at=datetime.now(UTC),
    )
    db.add(invitation)
    await db.commit()
    await db.refresh(invitation)
    return invitation


# ---------------------------------------------------------------------------
# Moderation
# ---------------------------------------------------------------------------


async def ban_member(
    db: AsyncSession,
    *,
    room: Room,
    actor: User,
    target_user_id: uuid.UUID,
) -> RoomBan:
    """Remove a member and add them to the room ban list.

    Rules:
    - Owner cannot be banned.
    - Admin cannot ban another admin (only the owner can do that).
    """
    actor_member = await require_admin_or_owner(db, room.id, actor.id)

    target_member_result = await db.execute(
        select(RoomMember).where(
            RoomMember.room_id == room.id,
            RoomMember.user_id == target_user_id,
        )
    )
    target_member = target_member_result.scalar_one_or_none()
    if target_member is None:
        raise HTTPException(status_code=404, detail="User is not a member of this room")
    if target_member.role == "owner":
        raise HTTPException(status_code=403, detail="Cannot ban the room owner")
    if actor_member.role == "admin" and target_member.role == "admin":
        raise HTTPException(status_code=403, detail="Admins cannot ban other admins")

    existing_ban = await db.execute(
        select(RoomBan).where(
            RoomBan.room_id == room.id,
            RoomBan.user_id == target_user_id,
        )
    )
    if existing_ban.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="User is already banned")

    await db.execute(
        delete(RoomMember).where(
            RoomMember.room_id == room.id,
            RoomMember.user_id == target_user_id,
        )
    )

    ban = RoomBan(
        room_id=room.id,
        user_id=target_user_id,
        banned_by=actor.id,
        banned_at=datetime.now(UTC),
    )
    db.add(ban)
    await db.commit()
    await db.refresh(ban)
    return ban


async def unban_member(
    db: AsyncSession,
    *,
    room: Room,
    actor: User,
    target_user_id: uuid.UUID,
) -> None:
    """Remove a ban entry, allowing the user to rejoin the room."""
    await require_admin_or_owner(db, room.id, actor.id)

    result = await db.execute(
        select(RoomBan).where(
            RoomBan.room_id == room.id,
            RoomBan.user_id == target_user_id,
        )
    )
    ban = result.scalar_one_or_none()
    if ban is None:
        raise HTTPException(status_code=404, detail="Ban record not found")

    await db.execute(
        delete(RoomBan).where(
            RoomBan.room_id == room.id,
            RoomBan.user_id == target_user_id,
        )
    )
    await db.commit()


async def update_member_role(
    db: AsyncSession,
    *,
    room: Room,
    actor: User,
    target_user_id: uuid.UUID,
    new_role: str,
) -> RoomMember:
    """Promote or demote a member; only the room owner may call this."""
    await require_owner(db, room.id, actor.id)

    if target_user_id == actor.id:
        raise HTTPException(status_code=400, detail="Owner cannot change their own role")

    result = await db.execute(
        select(RoomMember).where(
            RoomMember.room_id == room.id,
            RoomMember.user_id == target_user_id,
        )
    )
    target_member = result.scalar_one_or_none()
    if target_member is None:
        raise HTTPException(status_code=404, detail="User is not a member of this room")
    if target_member.role == "owner":
        raise HTTPException(status_code=400, detail="Cannot change the owner's role")

    await db.execute(
        update(RoomMember)
        .where(RoomMember.room_id == room.id, RoomMember.user_id == target_user_id)
        .values(role=new_role)
    )
    await db.commit()
    await db.refresh(target_member)
    return target_member


# ---------------------------------------------------------------------------
# List helpers
# ---------------------------------------------------------------------------


async def list_members(
    db: AsyncSession,
    room_id: uuid.UUID,
) -> list[tuple[RoomMember, str]]:
    """Return (RoomMember, username) tuples ordered by role then username."""
    stmt = (
        select(RoomMember, User.username)
        .join(User, RoomMember.user_id == User.id)
        .where(RoomMember.room_id == room_id)
        .order_by(RoomMember.role, User.username)
    )
    result = await db.execute(stmt)
    return [(row.RoomMember, row.username) for row in result.all()]


async def list_bans(
    db: AsyncSession,
    room_id: uuid.UUID,
) -> list[tuple[RoomBan, str]]:
    """Return (RoomBan, username) tuples ordered newest-first."""
    stmt = (
        select(RoomBan, User.username)
        .join(User, RoomBan.user_id == User.id)
        .where(RoomBan.room_id == room_id)
        .order_by(RoomBan.banned_at.desc())
    )
    result = await db.execute(stmt)
    return [(row.RoomBan, row.username) for row in result.all()]
