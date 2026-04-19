import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------


class RoomCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    visibility: str = Field(default="public")

    @field_validator("visibility")
    @classmethod
    def validate_visibility(cls, v: str) -> str:
        if v not in ("public", "private"):
            raise ValueError("visibility must be 'public' or 'private'")
        return v

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("name cannot be blank")
        return v


class RoomInviteRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=50)


class BanRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class RoleUpdateRequest(BaseModel):
    role: str = Field(...)

    @field_validator("role")
    @classmethod
    def validate_role(cls, v: str) -> str:
        if v not in ("admin", "member"):
            raise ValueError("role must be 'admin' or 'member'")
        return v


class RoomListQuery(BaseModel):
    q: str | None = Field(default=None)
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


# ---------------------------------------------------------------------------
# Response schemas
# ---------------------------------------------------------------------------


class RoomResponse(BaseModel):
    model_config = {"from_attributes": True}

    id: uuid.UUID
    name: str
    description: str | None
    visibility: str
    owner_id: uuid.UUID
    created_at: datetime
    member_count: int | None = None


class RoomMemberResponse(BaseModel):
    model_config = {"from_attributes": True}

    user_id: uuid.UUID
    username: str
    role: str
    joined_at: datetime


class RoomBanResponse(BaseModel):
    model_config = {"from_attributes": True}

    user_id: uuid.UUID
    username: str
    banned_by: uuid.UUID
    banned_at: datetime


class RoomInvitationResponse(BaseModel):
    model_config = {"from_attributes": True}

    id: uuid.UUID
    room_id: uuid.UUID
    invited_user_id: uuid.UUID
    invited_by: uuid.UUID
    created_at: datetime
    accepted_at: datetime | None
