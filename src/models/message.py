"""Message SQLAlchemy model."""
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.core.database import Base


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint(
            "(room_id IS NULL) != (dm_pair_id IS NULL)",
            name="ck_messages_exactly_one_parent",
        ),
        # Partial indexes for keyset pagination performance
        Index(
            "ix_messages_room_created_at",
            "room_id",
            "created_at",
            postgresql_where="deleted_at IS NULL",
        ),
        Index(
            "ix_messages_dm_pair_created_at",
            "dm_pair_id",
            "created_at",
            postgresql_where="deleted_at IS NULL",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    # Global monotonic sequence; assigned by PostgreSQL sequence at INSERT.
    # Clients use this as a watermark: if last_seen_seq < max_seq_in_chat,
    # they know messages were missed and trigger a sync.
    seq: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default=text("nextval('messages_seq_seq')"),
        unique=True,
        index=True,
    )
    room_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("rooms.id", ondelete="CASCADE"),
        nullable=True,
        default=None,
        index=True,
    )
    dm_pair_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("dm_pairs.id", ondelete="CASCADE"),
        nullable=True,
        default=None,
        index=True,
    )
    author_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
    )
    body: Mapped[str] = mapped_column(
        String(3072),
        nullable=False,
    )
    reply_to_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("messages.id"),
        nullable=True,
        default=None,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    edited_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )
