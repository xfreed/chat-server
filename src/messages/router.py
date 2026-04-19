"""FastAPI router for messaging (Phase 3A)."""
from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from src.auth.dependencies import get_current_user
from src.core.database import get_db
from src.friends.service import can_dm, get_or_create_dm_pair
from src.messages import service
from src.messages.pubsub import clear_unread
from src.messages.schemas import AttachmentOut, MessageCreate, MessageEdit, MessageOut
from src.models.attachment import Attachment
from src.models.friendship import DmPair
from src.models.message import Message
from src.models.user import User

router = APIRouter(tags=["messages"])

ChatKind = Literal["room", "dm"]


# ---------------------------------------------------------------------------
# Helper: build MessageOut from (Message, username) tuple
# ---------------------------------------------------------------------------


def _build_out(msg: Message, author_username: str, attachments: list[Attachment] | None = None) -> MessageOut:
    body = "[deleted]" if msg.deleted_at is not None else msg.body
    return MessageOut(
        id=msg.id,
        seq=msg.seq,
        room_id=msg.room_id,
        dm_pair_id=msg.dm_pair_id,
        author_id=msg.author_id,
        author_username=author_username,
        body=body,
        reply_to_id=msg.reply_to_id,
        created_at=msg.created_at,
        edited_at=msg.edited_at,
        is_deleted=msg.deleted_at is not None,
        attachments=[AttachmentOut.model_validate(a) for a in (attachments or [])],
    )


# ---------------------------------------------------------------------------
# GET /api/chats/{kind}/{id}/messages
# ---------------------------------------------------------------------------


@router.get(
    "/api/chats/{kind}/{chat_id}/messages",
    response_model=list[MessageOut],
)
async def get_messages(
    kind: ChatKind,
    chat_id: uuid.UUID,
    before: uuid.UUID | None = Query(default=None, description="Cursor: message UUID"),
    limit: int = Query(default=50, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[MessageOut]:
    if kind == "room":
        rows = await service.list_room_messages(
            db, room_id=chat_id, user_id=current_user.id, before=before, limit=limit
        )
    else:
        rows = await service.list_dm_messages(
            db, dm_pair_id=chat_id, user_id=current_user.id, before=before, limit=limit
        )
    return [_build_out(msg, username, atts) for msg, username, atts in rows]


# ---------------------------------------------------------------------------
# GET /api/chats/{kind}/{id}/messages/search
# ---------------------------------------------------------------------------


@router.get(
    "/api/chats/{kind}/{chat_id}/messages/search",
    response_model=list[MessageOut],
)
async def search_messages(
    kind: ChatKind,
    chat_id: uuid.UUID,
    q: str = Query(..., min_length=1, max_length=200),
    limit: int = Query(default=20, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[MessageOut]:
    if kind == "room":
        rows = await service.search_room_messages(
            db, room_id=chat_id, user_id=current_user.id, q=q, limit=limit
        )
    else:
        rows = await service.search_dm_messages(
            db, dm_pair_id=chat_id, user_id=current_user.id, q=q, limit=limit
        )
    return [_build_out(msg, username, atts) for msg, username, atts in rows]


# ---------------------------------------------------------------------------
# POST /api/chats/{kind}/{id}/messages
# ---------------------------------------------------------------------------


@router.post(
    "/api/chats/{kind}/{chat_id}/messages",
    response_model=MessageOut,
    status_code=201,
)
async def send_message(
    kind: ChatKind,
    chat_id: uuid.UUID,
    body: MessageCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MessageOut:
    if kind == "room":
        msg = await service.send_room_message(
            db,
            room_id=chat_id,
            author=current_user,
            body=body.body,
            reply_to_id=body.reply_to_id,
            attachment_ids=body.attachment_ids,
        )
    else:
        # kind == "dm": chat_id is a dm_pair_id
        msg = await service.send_dm_message_by_pair(
            db,
            dm_pair_id=chat_id,
            author=current_user,
            body=body.body,
            reply_to_id=body.reply_to_id,
            attachment_ids=body.attachment_ids,
        )
    atts = await service.fetch_message_attachments(db, msg.id)
    return _build_out(msg, current_user.username, atts)


# ---------------------------------------------------------------------------
# PATCH /api/messages/{id}
# ---------------------------------------------------------------------------


@router.patch("/api/messages/{message_id}", response_model=MessageOut)
async def edit_message(
    message_id: uuid.UUID,
    body: MessageEdit,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MessageOut:
    msg = await service.edit_message(
        db,
        message_id=message_id,
        author=current_user,
        new_body=body.body,
    )
    atts = await service.fetch_message_attachments(db, msg.id)
    return _build_out(msg, current_user.username, atts)


# ---------------------------------------------------------------------------
# DELETE /api/messages/{id}
# ---------------------------------------------------------------------------


@router.delete("/api/messages/{message_id}", status_code=204)
async def delete_message(
    message_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    await service.delete_message(db, message_id=message_id, actor=current_user)


# ---------------------------------------------------------------------------
# POST /api/chats/{kind}/{id}/read
# ---------------------------------------------------------------------------


@router.post("/api/chats/{kind}/{chat_id}/read", status_code=204)
async def mark_read(
    kind: ChatKind,
    chat_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    await clear_unread(str(current_user.id), kind, str(chat_id))


# ---------------------------------------------------------------------------
# GET/POST /api/dm/{user_id} — get or create DM pair with another user
# ---------------------------------------------------------------------------

class DmPairOut(BaseModel):
    dm_pair_id: uuid.UUID
    other_user_id: uuid.UUID


class DmListItem(BaseModel):
    dm_pair_id: uuid.UUID
    other_user_id: uuid.UUID
    other_username: str


@router.get("/api/dms", response_model=list[DmListItem])
async def list_dms(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[DmListItem]:
    OtherUser = aliased(User)
    result = await db.execute(
        select(DmPair, OtherUser)
        .join(
            OtherUser,
            or_(
                and_(DmPair.user_a == current_user.id, OtherUser.id == DmPair.user_b),
                and_(DmPair.user_b == current_user.id, OtherUser.id == DmPair.user_a),
            ),
        )
        .where(
            or_(DmPair.user_a == current_user.id, DmPair.user_b == current_user.id)
        )
    )
    rows = result.all()
    return [
        DmListItem(dm_pair_id=pair.id, other_user_id=other.id, other_username=other.username)
        for pair, other in rows
    ]


@router.post("/api/dm/{target_user_id}", response_model=DmPairOut, status_code=200)
async def open_dm(
    target_user_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DmPairOut:
    """Get or create a DM conversation with another user (must be friends, no mutual ban)."""
    allowed = await can_dm(current_user.id, target_user_id, db)
    if not allowed:
        raise HTTPException(
            status_code=403,
            detail="Cannot open DM: not friends or a ban exists between users",
        )
    pair = await get_or_create_dm_pair(current_user.id, target_user_id, db)
    return DmPairOut(dm_pair_id=pair.id, other_user_id=target_user_id)
