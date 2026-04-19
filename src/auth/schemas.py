import uuid
from datetime import datetime

from pydantic import BaseModel, EmailStr, field_validator

# ── Request bodies ────────────────────────────────────────────────────────────

class RegisterRequest(BaseModel):
    email: EmailStr
    username: str
    password: str

    @field_validator("username")
    @classmethod
    def username_valid(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("username cannot be empty")
        if len(v) > 64:
            raise ValueError("username too long (max 64)")
        return v

    @field_validator("password")
    @classmethod
    def password_min_length(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("password must be at least 8 characters")
        return v


class LoginRequest(BaseModel):
    username_or_email: str
    password: str


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def password_min_length(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("password must be at least 8 characters")
        return v


class ResetPasswordRequest(BaseModel):
    username: str
    recovery_code: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def password_min_length(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("password must be at least 8 characters")
        return v


# ── Response bodies ───────────────────────────────────────────────────────────

class RegisterResponse(BaseModel):
    recovery_code: str


class LoginResponse(BaseModel):
    user_id: uuid.UUID
    username: str


class SessionInfo(BaseModel):
    id: uuid.UUID
    ua: str | None
    ip: str | None
    created_at: datetime
    last_seen_at: datetime

    model_config = {"from_attributes": True}


class ResetPasswordResponse(BaseModel):
    new_recovery_code: str


class MeResponse(BaseModel):
    id: uuid.UUID
    username: str
    email: str
