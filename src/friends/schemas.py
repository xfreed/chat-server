import uuid
from datetime import datetime

from pydantic import BaseModel, field_validator

# ── Request bodies ─────────────────────────────────────────────────────────────

class FriendRequestBody(BaseModel):
    target_username: str
    message: str | None = None

    @field_validator("target_username")
    @classmethod
    def target_username_nonempty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("target_username cannot be empty")
        return v

    @field_validator("message")
    @classmethod
    def message_max_length(cls, v: str | None) -> str | None:
        if v is not None and len(v) > 500:
            raise ValueError("message too long (max 500 characters)")
        return v


# ── Response bodies ────────────────────────────────────────────────────────────

class FriendshipOut(BaseModel):
    """Represents a friendship record as seen by the current user."""

    user_a: uuid.UUID
    user_b: uuid.UUID
    status: str
    requester_id: uuid.UUID
    message: str | None
    created_at: datetime

    # Convenience: the other side's user_id, populated in service layer
    other_user_id: uuid.UUID
    other_username: str | None = None

    model_config = {"from_attributes": True}


class PendingRequestOut(BaseModel):
    """Represents a pending friend request (incoming or outgoing)."""

    other_user_id: uuid.UUID
    other_username: str
    requester_id: uuid.UUID
    message: str | None
    created_at: datetime

    model_config = {"from_attributes": True}


class UserBanOut(BaseModel):
    blocked_id: uuid.UUID
    created_at: datetime

    model_config = {"from_attributes": True}
