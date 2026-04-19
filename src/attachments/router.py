"""FastAPI router for file upload and auth-checked download."""
from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import aiofiles
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.attachments.schemas import AttachmentUploadResponse
from src.auth.dependencies import get_current_user
from src.core.database import get_db
from src.models.attachment import Attachment
from src.models.friendship import DmPair
from src.models.message import Message
from src.models.room import RoomMember
from src.models.user import User
from src.storage.local_fs import StorageResult, get_file_path, save_upload

router = APIRouter(prefix="/api", tags=["attachments"])

# NOTE: When messages/service.py is implemented, link attachment_ids to the new
# message after creation using:
#
#   from sqlalchemy import update
#   from src.models.attachment import Attachment
#
#   if attachment_ids:
#       await db.execute(
#           update(Attachment)
#           .where(
#               Attachment.id.in_(attachment_ids),
#               Attachment.uploaded_by == author.id,
#               Attachment.message_id == None,
#           )
#           .values(message_id=message.id)
#       )
#       await db.commit()


# ---------------------------------------------------------------------------
# ACL helper
# ---------------------------------------------------------------------------


async def _check_attachment_access(
    attachment: Attachment,
    user_id: uuid.UUID,
    db: AsyncSession,
) -> bool:
    """Return True if user_id is allowed to access the given attachment."""
    # Orphan (not yet linked to a message) — only uploader may access
    if attachment.message_id is None:
        return attachment.uploaded_by == user_id

    # Fetch parent message
    msg = await db.get(Message, attachment.message_id)
    if msg is None:
        return False

    if msg.room_id is not None:
        # Room message — user must be a current room member
        result = await db.execute(
            select(RoomMember).where(
                RoomMember.room_id == msg.room_id,
                RoomMember.user_id == user_id,
            )
        )
        return result.scalar_one_or_none() is not None

    if msg.dm_pair_id is not None:
        # DM message — user must be one of the two participants
        pair = await db.get(DmPair, msg.dm_pair_id)
        if pair is None:
            return False
        return user_id in (pair.user_a, pair.user_b)

    return False


# ---------------------------------------------------------------------------
# Upload endpoint
# ---------------------------------------------------------------------------


@router.post("/uploads", response_model=AttachmentUploadResponse, status_code=201)
async def upload_file(
    file: UploadFile = File(...),
    comment: str | None = Form(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> AttachmentUploadResponse:
    """
    Accept a multipart upload, persist to content-addressed storage, and
    create an Attachment row with message_id=NULL (linked when the message
    is later created).
    """
    data = await file.read()

    try:
        result: StorageResult = await save_upload(data, file.filename or "upload")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    attachment = Attachment(
        id=uuid.uuid4(),
        message_id=None,
        kind=result.kind,
        filename=file.filename or "upload",
        mime=result.mime,
        size=result.size,
        sha256=result.sha256,
        storage_path=result.storage_path,
        comment=comment,
        uploaded_by=user.id,
        uploaded_at=datetime.now(UTC),
    )
    db.add(attachment)
    await db.commit()
    await db.refresh(attachment)

    return AttachmentUploadResponse(
        id=str(attachment.id),
        kind=attachment.kind,
        filename=attachment.filename,
        size=attachment.size,
        mime=attachment.mime,
    )


# ---------------------------------------------------------------------------
# Download endpoint
# ---------------------------------------------------------------------------


@router.get("/files/{file_id}")
async def download_file(
    file_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> StreamingResponse:
    """
    Auth-checked streaming download.  ACL rules:
      - Orphan attachment (no message_id): uploader only.
      - Room attachment: current room members only.
      - DM attachment: the two DM participants only.
    """
    attachment = await db.get(Attachment, file_id)
    if attachment is None:
        raise HTTPException(status_code=404, detail="Attachment not found")

    allowed = await _check_attachment_access(attachment, user.id, db)
    if not allowed:
        raise HTTPException(status_code=403, detail="Access denied")

    path = get_file_path(attachment.storage_path)
    if not path.exists():
        raise HTTPException(status_code=404, detail="File not found on disk")

    async def file_iterator() -> AsyncIterator[bytes]:
        async with aiofiles.open(str(path), "rb") as fh:
            while True:
                chunk = await fh.read(65536)
                if not chunk:
                    break
                yield chunk

    return StreamingResponse(
        file_iterator(),
        media_type=attachment.mime,
        headers={
            "Content-Disposition": f'attachment; filename="{attachment.filename}"',
            "Content-Length": str(attachment.size),
        },
    )
