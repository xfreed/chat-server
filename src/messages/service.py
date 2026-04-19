"""Business logic for messaging: send, edit, delete, paginate, and sync.

Unread counters and pub/sub publishing live in messages.pubsub; this module
focuses on database operations and ACL checks.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.friends.service import can_dm, get_or_create_dm_pair
from src.messages.pubsub import (  # re-exported for router
    increment_unread,
    publish_event,
)
from src.models.attachment import Attachment
from src.models.friendship import DmPair
from src.models.message import Message
from src.models.room import RoomMember
from src.models.user import User

# Maximum UTF-8 byte length for a message body (3 KB per spec).
BODY_MAX_BYTES = 3072


# ---------------------------------------------------------------------------
# Serialization helper
# ---------------------------------------------------------------------------


def _message_to_dict(msg: Message, author_username: str, attachments: list[Attachment] | None = None) -> dict[str, object]:
    """Build a dict representation of a message for WS events."""
    body = "[deleted]" if msg.deleted_at is not None else msg.body
    return {
        "id": str(msg.id),
        "seq": msg.seq,
        "room_id": str(msg.room_id) if msg.room_id else None,
        "dm_pair_id": str(msg.dm_pair_id) if msg.dm_pair_id else None,
        "author_id": str(msg.author_id),
        "author_username": author_username,
        "body": body,
        "reply_to_id": str(msg.reply_to_id) if msg.reply_to_id else None,
        "created_at": msg.created_at.isoformat(),
        "edited_at": msg.edited_at.isoformat() if msg.edited_at else None,
        "is_deleted": msg.deleted_at is not None,
        "attachments": [
            {"id": str(a.id), "kind": a.kind, "filename": a.filename, "mime": a.mime, "size": a.size, "comment": a.comment}
            for a in (attachments or [])
        ],
    }


# ---------------------------------------------------------------------------
# Room membership helpers
# ---------------------------------------------------------------------------


async def _get_room_member(
    db: AsyncSession, room_id: uuid.UUID, user_id: uuid.UUID
) -> RoomMember | None:
    result = await db.execute(
        select(RoomMember).where(
            and_(RoomMember.room_id == room_id, RoomMember.user_id == user_id)
        )
    )
    return result.scalar_one_or_none()


async def _require_room_member(
    db: AsyncSession, room_id: uuid.UUID, user_id: uuid.UUID
) -> RoomMember:
    member = await _get_room_member(db, room_id, user_id)
    if member is None:
        raise HTTPException(status_code=403, detail="You are not a member of this room")
    return member


async def _get_all_room_member_ids(
    db: AsyncSession, room_id: uuid.UUID
) -> list[uuid.UUID]:
    result = await db.execute(
        select(RoomMember.user_id).where(RoomMember.room_id == room_id)
    )
    return list(result.scalars().all())


# ---------------------------------------------------------------------------
# DM pair helpers
# ---------------------------------------------------------------------------


async def _get_dm_pair_or_404(db: AsyncSession, dm_pair_id: uuid.UUID) -> DmPair:
    pair = await db.get(DmPair, dm_pair_id)
    if pair is None:
        raise HTTPException(status_code=404, detail="DM conversation not found")
    return pair


async def _require_dm_participant(
    db: AsyncSession, dm_pair_id: uuid.UUID, user_id: uuid.UUID
) -> DmPair:
    pair = await _get_dm_pair_or_404(db, dm_pair_id)
    if pair.user_a != user_id and pair.user_b != user_id:
        raise HTTPException(status_code=403, detail="You are not part of this conversation")
    return pair


def _other_dm_user(pair: DmPair, user_id: uuid.UUID) -> uuid.UUID:
    return pair.user_b if pair.user_a == user_id else pair.user_a


# ---------------------------------------------------------------------------
# Fetch messages with author username
# ---------------------------------------------------------------------------


async def _fetch_attachments_bulk(
    db: AsyncSession, message_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[Attachment]]:
    """Batch-load attachments grouped by message_id."""
    if not message_ids:
        return {}
    result = await db.execute(
        select(Attachment).where(Attachment.message_id.in_(message_ids))
    )
    grouped: dict[uuid.UUID, list[Attachment]] = {}
    for att in result.scalars().all():
        if att.message_id is not None:
            grouped.setdefault(att.message_id, []).append(att)
    return grouped


async def _fetch_messages_with_authors(
    db: AsyncSession, messages: list[Message]
) -> list[tuple[Message, str, list[Attachment]]]:
    """Batch-load author usernames and attachments for a list of messages."""
    if not messages:
        return []

    author_ids = list({msg.author_id for msg in messages})
    result = await db.execute(
        select(User.id, User.username).where(User.id.in_(author_ids))
    )
    username_map: dict[uuid.UUID, str] = {row.id: row.username for row in result}

    message_ids = [msg.id for msg in messages]
    att_map = await _fetch_attachments_bulk(db, message_ids)

    return [(msg, username_map.get(msg.author_id, "unknown"), att_map.get(msg.id, [])) for msg in messages]


async def fetch_message_attachments(db: AsyncSession, message_id: uuid.UUID) -> list[Attachment]:
    """Fetch all attachments for a single message (for REST responses)."""
    result = await db.execute(
        select(Attachment).where(Attachment.message_id == message_id)
    )
    return list(result.scalars().all())


# ---------------------------------------------------------------------------
# Listing (keyset paginated)
# ---------------------------------------------------------------------------


async def list_room_messages(
    db: AsyncSession,
    room_id: uuid.UUID,
    user_id: uuid.UUID,
    before: uuid.UUID | None,
    limit: int,
) -> list[tuple[Message, str, list[Attachment]]]:
    """Return messages for a room, newest first, keyset paginated."""
    await _require_room_member(db, room_id, user_id)

    query = select(Message).where(
        and_(
            Message.room_id == room_id,
            Message.deleted_at.is_(None),
        )
    )

    if before is not None:
        cursor_msg = await db.get(Message, before)
        if cursor_msg is None:
            raise HTTPException(status_code=404, detail="Cursor message not found")
        # Fetch messages strictly older than cursor
        query = query.where(
            or_(
                Message.created_at < cursor_msg.created_at,
                and_(
                    Message.created_at == cursor_msg.created_at,
                    Message.id < cursor_msg.id,
                ),
            )
        )

    query = query.order_by(Message.created_at.desc(), Message.id.desc()).limit(limit)
    result = await db.execute(query)
    messages = list(result.scalars().all())
    return await _fetch_messages_with_authors(db, messages)


async def list_dm_messages(
    db: AsyncSession,
    dm_pair_id: uuid.UUID,
    user_id: uuid.UUID,
    before: uuid.UUID | None,
    limit: int,
) -> list[tuple[Message, str, list[Attachment]]]:
    """Return messages for a DM conversation, newest first, keyset paginated."""
    await _require_dm_participant(db, dm_pair_id, user_id)

    query = select(Message).where(
        and_(
            Message.dm_pair_id == dm_pair_id,
            Message.deleted_at.is_(None),
        )
    )

    if before is not None:
        cursor_msg = await db.get(Message, before)
        if cursor_msg is None:
            raise HTTPException(status_code=404, detail="Cursor message not found")
        query = query.where(
            or_(
                Message.created_at < cursor_msg.created_at,
                and_(
                    Message.created_at == cursor_msg.created_at,
                    Message.id < cursor_msg.id,
                ),
            )
        )

    query = query.order_by(Message.created_at.desc(), Message.id.desc()).limit(limit)
    result = await db.execute(query)
    messages = list(result.scalars().all())
    return await _fetch_messages_with_authors(db, messages)


# ---------------------------------------------------------------------------
# Search messages
# ---------------------------------------------------------------------------


async def search_room_messages(
    db: AsyncSession,
    room_id: uuid.UUID,
    user_id: uuid.UUID,
    q: str,
    limit: int,
) -> list[tuple[Message, str, list[Attachment]]]:
    """Full-text search (ILIKE) over room message bodies."""
    await _require_room_member(db, room_id, user_id)
    result = await db.execute(
        select(Message)
        .where(
            and_(
                Message.room_id == room_id,
                Message.deleted_at.is_(None),
                Message.body.ilike(f"%{q}%"),
            )
        )
        .order_by(Message.created_at.desc())
        .limit(limit)
    )
    return await _fetch_messages_with_authors(db, list(result.scalars().all()))


async def search_dm_messages(
    db: AsyncSession,
    dm_pair_id: uuid.UUID,
    user_id: uuid.UUID,
    q: str,
    limit: int,
) -> list[tuple[Message, str, list[Attachment]]]:
    """Full-text search (ILIKE) over DM message bodies."""
    await _require_dm_participant(db, dm_pair_id, user_id)
    result = await db.execute(
        select(Message)
        .where(
            and_(
                Message.dm_pair_id == dm_pair_id,
                Message.deleted_at.is_(None),
                Message.body.ilike(f"%{q}%"),
            )
        )
        .order_by(Message.created_at.desc())
        .limit(limit)
    )
    return await _fetch_messages_with_authors(db, list(result.scalars().all()))


# ---------------------------------------------------------------------------
# Send message
# ---------------------------------------------------------------------------


async def _link_attachments(
    db: AsyncSession,
    message_id: uuid.UUID,
    attachment_ids: list[uuid.UUID],
    uploaded_by: uuid.UUID,
) -> list[Attachment]:
    """Claim orphan attachments uploaded by this user and link them to a message."""
    if not attachment_ids:
        return []
    await db.execute(
        update(Attachment)
        .where(
            Attachment.id.in_(attachment_ids),
            Attachment.uploaded_by == uploaded_by,
            Attachment.message_id.is_(None),
        )
        .values(message_id=message_id)
    )
    await db.commit()
    result = await db.execute(
        select(Attachment).where(Attachment.message_id == message_id)
    )
    return list(result.scalars().all())


async def send_room_message(
    db: AsyncSession,
    room_id: uuid.UUID,
    author: User,
    body: str,
    reply_to_id: uuid.UUID | None,
    attachment_ids: list[uuid.UUID] | None = None,
) -> Message:
    if len(body.encode("utf-8")) > BODY_MAX_BYTES:
        raise HTTPException(status_code=400, detail="Message body exceeds 3072 bytes")

    await _require_room_member(db, room_id, author.id)

    if reply_to_id is not None:
        reply_msg = await db.get(Message, reply_to_id)
        if reply_msg is None or reply_msg.room_id != room_id:
            raise HTTPException(status_code=400, detail="Reply target not found in this room")

    now = datetime.now(UTC)
    msg = Message(
        id=uuid.uuid4(),
        room_id=room_id,
        dm_pair_id=None,
        author_id=author.id,
        body=body,
        reply_to_id=reply_to_id,
        created_at=now,
        edited_at=None,
        deleted_at=None,
    )
    db.add(msg)
    await db.commit()
    await db.refresh(msg)

    atts = await _link_attachments(db, msg.id, attachment_ids or [], author.id)

    # Increment unread for all members except the author
    member_ids = await _get_all_room_member_ids(db, room_id)
    for mid in member_ids:
        if mid != author.id:
            await increment_unread(str(mid), "room", str(room_id))

    # Publish WS event
    event_data = _message_to_dict(msg, author.username, atts)
    await publish_event(f"room:{room_id}", {"type": "message", "data": event_data})

    return msg


async def send_dm_message(
    db: AsyncSession,
    target_user_id: uuid.UUID,
    author: User,
    body: str,
    reply_to_id: uuid.UUID | None,
    attachment_ids: list[uuid.UUID] | None = None,
) -> Message:
    if len(body.encode("utf-8")) > BODY_MAX_BYTES:
        raise HTTPException(status_code=400, detail="Message body exceeds 3072 bytes")

    allowed = await can_dm(author.id, target_user_id, db)
    if not allowed:
        raise HTTPException(
            status_code=403,
            detail="Cannot send DM: not friends or a ban exists between users",
        )

    dm_pair = await get_or_create_dm_pair(author.id, target_user_id, db)

    if reply_to_id is not None:
        reply_msg = await db.get(Message, reply_to_id)
        if reply_msg is None or reply_msg.dm_pair_id != dm_pair.id:
            raise HTTPException(status_code=400, detail="Reply target not found in this DM")

    now = datetime.now(UTC)
    msg = Message(
        id=uuid.uuid4(),
        room_id=None,
        dm_pair_id=dm_pair.id,
        author_id=author.id,
        body=body,
        reply_to_id=reply_to_id,
        created_at=now,
        edited_at=None,
        deleted_at=None,
    )
    db.add(msg)
    await db.commit()
    await db.refresh(msg)

    atts = await _link_attachments(db, msg.id, attachment_ids or [], author.id)

    # Increment unread for the other user only
    await increment_unread(str(target_user_id), "dm", str(dm_pair.id))

    # Publish WS event
    event_data = _message_to_dict(msg, author.username, atts)
    await publish_event(f"dm:{dm_pair.id}", {"type": "message", "data": event_data})

    return msg


# ---------------------------------------------------------------------------
# Edit message
# ---------------------------------------------------------------------------


async def edit_message(
    db: AsyncSession,
    message_id: uuid.UUID,
    author: User,
    new_body: str,
) -> Message:
    if len(new_body.encode("utf-8")) > BODY_MAX_BYTES:
        raise HTTPException(status_code=400, detail="Message body exceeds 3072 bytes")

    msg = await db.get(Message, message_id)
    if msg is None:
        raise HTTPException(status_code=404, detail="Message not found")
    if msg.deleted_at is not None:
        raise HTTPException(status_code=409, detail="Cannot edit a deleted message")
    if msg.author_id != author.id:
        raise HTTPException(status_code=403, detail="You can only edit your own messages")

    msg.body = new_body
    msg.edited_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(msg)

    # Publish WS event
    channel = f"room:{msg.room_id}" if msg.room_id else f"dm:{msg.dm_pair_id}"
    await publish_event(channel, {
        "type": "message_edited",
        "data": {
            "id": str(msg.id),
            "body": msg.body,
            "edited_at": msg.edited_at.isoformat(),
        },
    })

    return msg


# ---------------------------------------------------------------------------
# Delete message
# ---------------------------------------------------------------------------


async def delete_message(
    db: AsyncSession,
    message_id: uuid.UUID,
    actor: User,
) -> Message:
    msg = await db.get(Message, message_id)
    if msg is None:
        raise HTTPException(status_code=404, detail="Message not found")
    if msg.deleted_at is not None:
        raise HTTPException(status_code=409, detail="Message already deleted")

    authorized = False

    # Author can always delete their own message
    if msg.author_id == actor.id:
        authorized = True

    # Room admin/owner can delete any message in their room
    if not authorized and msg.room_id is not None:
        member = await _get_room_member(db, msg.room_id, actor.id)
        if member is not None and member.role in ("admin", "owner"):
            authorized = True

    if not authorized:
        raise HTTPException(
            status_code=403,
            detail="You do not have permission to delete this message",
        )

    msg.deleted_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(msg)

    # Publish WS event
    channel = f"room:{msg.room_id}" if msg.room_id else f"dm:{msg.dm_pair_id}"
    await publish_event(channel, {
        "type": "message_deleted",
        "data": {"id": str(msg.id)},
    })

    return msg


# ---------------------------------------------------------------------------
# Send-by-dm-pair-id path (used when the client already knows dm_pair_id)
# ---------------------------------------------------------------------------


async def send_dm_message_by_pair(
    db: AsyncSession,
    dm_pair_id: uuid.UUID,
    author: User,
    body: str,
    reply_to_id: uuid.UUID | None,
    attachment_ids: list[uuid.UUID] | None = None,
) -> Message:
    """Send a DM when the client provides the dm_pair_id directly."""
    if len(body.encode("utf-8")) > BODY_MAX_BYTES:
        raise HTTPException(status_code=400, detail="Message body exceeds 3072 bytes")

    pair = await _require_dm_participant(db, dm_pair_id, author.id)

    # Determine the other user and check DM eligibility
    other_user_id = _other_dm_user(pair, author.id)
    allowed = await can_dm(author.id, other_user_id, db)
    if not allowed:
        raise HTTPException(
            status_code=403,
            detail="Cannot send DM: not friends or a ban exists between users",
        )

    if reply_to_id is not None:
        reply_msg = await db.get(Message, reply_to_id)
        if reply_msg is None or reply_msg.dm_pair_id != dm_pair_id:
            raise HTTPException(status_code=400, detail="Reply target not found in this DM")

    now = datetime.now(UTC)
    msg = Message(
        id=uuid.uuid4(),
        room_id=None,
        dm_pair_id=dm_pair_id,
        author_id=author.id,
        body=body,
        reply_to_id=reply_to_id,
        created_at=now,
        edited_at=None,
        deleted_at=None,
    )
    db.add(msg)
    await db.commit()
    await db.refresh(msg)

    atts = await _link_attachments(db, msg.id, attachment_ids or [], author.id)

    # Increment unread for the other user
    await increment_unread(str(other_user_id), "dm", str(dm_pair_id))

    # Publish WS event
    event_data = _message_to_dict(msg, author.username, atts)
    await publish_event(f"dm:{dm_pair_id}", {"type": "message", "data": event_data})

    return msg


# ---------------------------------------------------------------------------
# Sync: recover messages missed during WS disconnect
# ---------------------------------------------------------------------------

# If the client missed more than this many messages, tell it to reload via REST.
SYNC_OVERFLOW_THRESHOLD = 200


async def get_messages_after_seq(
    db: AsyncSession,
    kind: str,
    chat_id: uuid.UUID,
    user_id: uuid.UUID,
    after_seq: int,
) -> list[dict[str, object]] | None:
    """
    Return messages with seq > after_seq for the given chat, ordered by seq ASC.

    Returns None when the gap is too large (> SYNC_OVERFLOW_THRESHOLD) — caller
    should tell the client to reload history via REST instead.

    ACL check: user must be a room member or DM participant.
    """
    if kind == "room":
        await _require_room_member(db, chat_id, user_id)
        condition = and_(
            Message.room_id == chat_id,
            Message.seq > after_seq,
            Message.deleted_at.is_(None),
        )
    else:
        await _require_dm_participant(db, chat_id, user_id)
        condition = and_(
            Message.dm_pair_id == chat_id,
            Message.seq > after_seq,
            Message.deleted_at.is_(None),
        )

    # Fetch one extra to detect overflow without loading all rows.
    result = await db.execute(
        select(Message)
        .where(condition)
        .order_by(Message.seq.asc())
        .limit(SYNC_OVERFLOW_THRESHOLD + 1)
    )
    messages = list(result.scalars().all())

    if len(messages) > SYNC_OVERFLOW_THRESHOLD:
        return None  # signal overflow

    rows = await _fetch_messages_with_authors(db, messages)
    return [_message_to_dict(msg, username, atts) for msg, username, atts in rows]
