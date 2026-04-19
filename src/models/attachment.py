"""Attachment SQLAlchemy model."""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.core.database import Base


class Attachment(Base):
    __tablename__ = "attachments"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("messages.id", ondelete="CASCADE"),
        nullable=True,
        default=None,
        index=True,
    )
    kind: Mapped[str] = mapped_column(
        String(8),
        nullable=False,
    )  # 'file' | 'image'
    filename: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
    mime: Mapped[str] = mapped_column(
        String(127),
        nullable=False,
    )
    size: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    # Content-hash of the file bytes; indexed for deduplication lookups.
    sha256: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        index=True,
    )
    # Relative path under uploads/: "{sha256[:2]}/{sha256}" — content-addressed.
    storage_path: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
    )
    comment: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
        default=None,
    )
    uploaded_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
    )
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
