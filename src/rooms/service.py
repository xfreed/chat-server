"""Business logic for room CRUD and membership.

Moderation helpers (bans, invitations, role updates, member/ban listings)
live in rooms.moderation to keep this file focused on lifecycle operations.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.attachment import Attachment
from src.models.message import Message
from src.models.room import Room, RoomBan, RoomInvitation, RoomMember
from src.models.user import User
from src.storage.local_fs import delete_file

# Hard cap per spec: rooms must not exceed 1 000 members.
MAX_ROOM_MEMBERS = 1000


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def get_room_or_404(db: AsyncSession, room_id: uuid.UUID) -> Room:
    room = await db.get(Room, room_id)
    if room is None or room.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Room not found")
    return room


async def get_member_or_403(
    db: AsyncSession, room_id: uuid.UUID, user_id: uuid.UUID
) -> RoomMember:
    result = await db.execute(
        select(RoomMember).where(
            RoomMember.room_id == room_id,
            RoomMember.user_id == user_id,
        )
    )
    member = result.scalar_one_or_none()
    if member is None:
        raise HTTPException(status_code=403, detail="Not a member of this room")
    return member


async def require_admin_or_owner(
    db: AsyncSession, room_id: uuid.UUID, user_id: uuid.UUID
) -> RoomMember:
    member = await get_member_or_403(db, room_id, user_id)
    if member.role not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Admin or owner required")
    return member


async def require_owner(
    db: AsyncSession, room_id: uuid.UUID, user_id: uuid.UUID
) -> RoomMember:
    member = await get_member_or_403(db, room_id, user_id)
    if member.role != "owner":
        raise HTTPException(status_code=403, detail="Owner required")
    return member


async def get_user_by_username(db: AsyncSession, username: str) -> User:
    result = await db.execute(
        select(User).where(User.username == username, User.deleted_at.is_(None))
    )
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return user


async def get_member_count(db: AsyncSession, room_id: uuid.UUID) -> int:
    result = await db.execute(
        select(func.count()).select_from(RoomMember).where(RoomMember.room_id == room_id)
    )
    return result.scalar_one()


# ---------------------------------------------------------------------------
# Room CRUD
# ---------------------------------------------------------------------------


async def create_room(
    db: AsyncSession,
    *,
    name: str,
    description: str | None,
    visibility: str,
    owner: User,
) -> Room:
    # Check name uniqueness
    existing = await db.execute(
        select(Room).where(Room.name == name, Room.deleted_at.is_(None))
    )
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="Room name already taken")

    room = Room(
        id=uuid.uuid4(),
        name=name,
        description=description,
        visibility=visibility,
        owner_id=owner.id,
        created_at=datetime.now(UTC),
    )
    db.add(room)
    await db.flush()  # get room.id before adding member

    # Add owner as member with role 'owner'
    member = RoomMember(
        room_id=room.id,
        user_id=owner.id,
        role="owner",
        joined_at=datetime.now(UTC),
    )
    db.add(member)
    await db.commit()
    await db.refresh(room)
    return room


async def list_public_rooms(
    db: AsyncSession,
    *,
    q: str | None,
    limit: int,
    offset: int,
) -> list[tuple[Room, int]]:
    """Return list of (room, member_count) tuples for public rooms."""
    count_subq = (
        select(RoomMember.room_id, func.count().label("member_count"))
        .group_by(RoomMember.room_id)
        .subquery()
    )

    stmt = (
        select(Room, func.coalesce(count_subq.c.member_count, 0).label("member_count"))
        .outerjoin(count_subq, Room.id == count_subq.c.room_id)
        .where(Room.visibility == "public", Room.deleted_at.is_(None))
    )

    if q:
        stmt = stmt.where(Room.name.ilike(f"%{q}%"))

    stmt = stmt.order_by(Room.created_at.desc()).limit(limit).offset(offset)

    result = await db.execute(stmt)
    return [(row.Room, row.member_count) for row in result.all()]


async def list_user_rooms(
    db: AsyncSession,
    user_id: uuid.UUID,
) -> list[tuple[Room, int]]:
    """Return rooms the user is a member of, with member counts."""
    count_subq = (
        select(RoomMember.room_id, func.count().label("member_count"))
        .group_by(RoomMember.room_id)
        .subquery()
    )

    stmt = (
        select(Room, func.coalesce(count_subq.c.member_count, 0).label("member_count"))
        .join(RoomMember, Room.id == RoomMember.room_id)
        .outerjoin(count_subq, Room.id == count_subq.c.room_id)
        .where(RoomMember.user_id == user_id, Room.deleted_at.is_(None))
        .order_by(Room.name)
    )

    result = await db.execute(stmt)
    return [(row.Room, row.member_count) for row in result.all()]


async def join_room(
    db: AsyncSession,
    *,
    room: Room,
    user: User,
) -> RoomMember:
    # Check not already banned
    ban_result = await db.execute(
        select(RoomBan).where(
            RoomBan.room_id == room.id,
            RoomBan.user_id == user.id,
        )
    )
    if ban_result.scalar_one_or_none() is not None:
        raise HTTPException(status_code=403, detail="You are banned from this room")

    # Check not already a member
    existing_member = await db.execute(
        select(RoomMember).where(
            RoomMember.room_id == room.id,
            RoomMember.user_id == user.id,
        )
    )
    if existing_member.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="Already a member of this room")

    # Private room requires invitation
    if room.visibility == "private":
        inv_result = await db.execute(
            select(RoomInvitation).where(
                RoomInvitation.room_id == room.id,
                RoomInvitation.invited_user_id == user.id,
                RoomInvitation.accepted_at.is_(None),
            )
        )
        invitation = inv_result.scalar_one_or_none()
        if invitation is None:
            raise HTTPException(
                status_code=403, detail="This room is private; an invitation is required"
            )
        # Mark invitation as accepted
        invitation.accepted_at = datetime.now(UTC)

    # Enforce max members
    count = await get_member_count(db, room.id)
    if count >= MAX_ROOM_MEMBERS:
        raise HTTPException(status_code=409, detail="Room is full (max 1000 members)")

    member = RoomMember(
        room_id=room.id,
        user_id=user.id,
        role="member",
        joined_at=datetime.now(UTC),
    )
    db.add(member)
    await db.commit()
    await db.refresh(member)
    return member


async def leave_room(
    db: AsyncSession,
    *,
    room: Room,
    user: User,
) -> None:
    member = await get_member_or_403(db, room.id, user.id)
    if member.role == "owner":
        raise HTTPException(status_code=400, detail="Owner cannot leave the room")

    await db.execute(
        delete(RoomMember).where(
            RoomMember.room_id == room.id,
            RoomMember.user_id == user.id,
        )
    )
    await db.commit()


async def delete_room(
    db: AsyncSession,
    *,
    room: Room,
    user: User,
) -> None:
    await require_owner(db, room.id, user.id)

    # Delete attachment files from disk before the DB cascade removes the rows.
    attachments_result = await db.execute(
        select(Attachment)
        .join(Message, Attachment.message_id == Message.id)
        .where(Message.room_id == room.id)
    )
    attachments = attachments_result.scalars().all()
    for att in attachments:
        await delete_file(att.storage_path)

    # Hard-delete child rows (CASCADE handles DB-side, but explicit for clarity)
    await db.execute(delete(RoomMember).where(RoomMember.room_id == room.id))
    await db.execute(delete(RoomBan).where(RoomBan.room_id == room.id))
    await db.execute(delete(RoomInvitation).where(RoomInvitation.room_id == room.id))

    # Soft-delete the room row
    room.deleted_at = datetime.now(UTC)
    await db.commit()


async def purge_owned_rooms(db: AsyncSession, owner_id: uuid.UUID) -> None:
    """Delete all rooms owned by a user (called on account deletion)."""
    result = await db.execute(
        select(Room).where(Room.owner_id == owner_id, Room.deleted_at.is_(None))
    )
    rooms = result.scalars().all()
    for room in rooms:
        attachments_result = await db.execute(
            select(Attachment)
            .join(Message, Attachment.message_id == Message.id)
            .where(Message.room_id == room.id)
        )
        for att in attachments_result.scalars().all():
            await delete_file(att.storage_path)
        await db.execute(delete(RoomMember).where(RoomMember.room_id == room.id))
        await db.execute(delete(RoomBan).where(RoomBan.room_id == room.id))
        await db.execute(delete(RoomInvitation).where(RoomInvitation.room_id == room.id))
        room.deleted_at = datetime.now(UTC)
    if rooms:
        await db.commit()

