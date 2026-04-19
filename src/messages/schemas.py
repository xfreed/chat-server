"""Pydantic v2 schemas for messaging."""
import uuid
from datetime import datetime

from pydantic import BaseModel, Field, model_validator


class AttachmentOut(BaseModel):
    id: uuid.UUID
    kind: str
    filename: str
    mime: str
    size: int
    comment: str | None

    model_config = {"from_attributes": True}


class MessageOut(BaseModel):
    id: uuid.UUID
    seq: int
    room_id: uuid.UUID | None
    dm_pair_id: uuid.UUID | None
    author_id: uuid.UUID
    author_username: str
    body: str
    reply_to_id: uuid.UUID | None
    created_at: datetime
    edited_at: datetime | None
    is_deleted: bool
    attachments: list[AttachmentOut] = []

    model_config = {"from_attributes": True}


class MessageCreate(BaseModel):
    body: str = Field(default="")
    reply_to_id: uuid.UUID | None = None
    attachment_ids: list[uuid.UUID] = Field(default_factory=list)

    @model_validator(mode="after")
    def require_body_or_attachment(self) -> "MessageCreate":
        if not self.body and not self.attachment_ids:
            raise ValueError("Message must have a body or at least one attachment")
        return self


class MessageEdit(BaseModel):
    body: str = Field(..., min_length=1)
