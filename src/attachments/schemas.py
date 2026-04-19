"""Pydantic v2 schemas for attachments."""
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class AttachmentUploadResponse(BaseModel):
    """Returned after a successful upload (before message linking)."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: str
    filename: str
    size: int
    mime: str


class AttachmentRead(BaseModel):
    """Full attachment record, used internally or in message payloads."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    message_id: uuid.UUID | None
    kind: str
    filename: str
    mime: str
    size: int
    sha256: str
    storage_path: str
    comment: str | None
    uploaded_by: uuid.UUID
    uploaded_at: datetime
