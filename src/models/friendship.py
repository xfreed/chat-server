"""Friendship, UserBan, and DmPair SQLAlchemy models.

Friendships and DM pairs are stored with a normalized pair ordering
(str(user_a) < str(user_b)) so each relationship has exactly one row
regardless of which user initiated it.  The friends.service._normalize_pair()
helper enforces this invariant before any insert or lookup.
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, PrimaryKeyConstraint, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.core.database import Base


class Friendship(Base):
    """Normalized friendship: user_a < user_b (compared as strings)."""

    __tablename__ = "friendships"
    __table_args__ = (
        PrimaryKeyConstraint("user_a", "user_b"),
    )

    user_a: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
    user_b: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
    )
    requester_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
    message: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
        default=None,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class UserBan(Base):
    """User-to-user ban: blocker bans blocked."""

    __tablename__ = "user_bans"
    __table_args__ = (
        PrimaryKeyConstraint("blocker_id", "blocked_id"),
    )

    blocker_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
    blocked_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class DmPair(Base):
    """Normalized DM pair: user_a < user_b (compared as strings)."""

    __tablename__ = "dm_pairs"
    __table_args__ = (
        UniqueConstraint("user_a", "user_b"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    user_a: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
    user_b: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
