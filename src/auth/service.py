"""Authentication and session management service.

Handles user registration (with one-time recovery code), login/logout, password
change and reset, session listing/revocation, and account deletion.

Session tokens are opaque random strings stored as sha256 hashes in both
PostgreSQL (for enumeration) and Redis (for fast per-request auth checks).
Recovery codes follow the same hash-at-rest pattern and rotate on each use.
"""
import hashlib
import json
import secrets
import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, Request, Response
from passlib.hash import argon2
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.core.redis import get_redis
from src.models.session import Session
from src.models.user import User
from src.rooms.service import purge_owned_rooms

# ── Helpers ───────────────────────────────────────────────────────────────────

def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _generate_recovery_code() -> str:
    return secrets.token_urlsafe(32)


def _generate_session_token() -> tuple[str, str]:
    """Return (plaintext_token, sha256_hex)."""
    token = secrets.token_urlsafe(32)
    return token, _hash_token(token)


async def _store_session_redis(
    token_hash: str,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
) -> None:
    redis = get_redis()
    payload = json.dumps({"user_id": str(user_id), "session_id": str(session_id)})
    await redis.set(
        f"sess:{token_hash}",
        payload,
        ex=settings.session_ttl_seconds,
    )


async def _revoke_session_redis(token_hash: str) -> None:
    redis = get_redis()
    await redis.delete(f"sess:{token_hash}")


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        settings.session_cookie_name,
        token,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        samesite="lax",
    )


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(settings.session_cookie_name)


# ── Register ──────────────────────────────────────────────────────────────────

async def register_user(
    db: AsyncSession,
    email: str,
    username: str,
    password: str,
) -> tuple[User, str]:
    """Create a new user. Returns (user, plaintext_recovery_code)."""
    # Check uniqueness
    existing = await db.execute(
        select(User).where(
            (User.email == email.lower()) | (User.username == username)
        )
    )
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="Email or username already taken")

    recovery_code = _generate_recovery_code()

    user = User(
        id=uuid.uuid4(),
        email=email.lower(),
        username=username,
        password_hash=argon2.hash(password),
        recovery_code_hash=argon2.hash(recovery_code),
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user, recovery_code


# ── Login ─────────────────────────────────────────────────────────────────────

async def login_user(
    db: AsyncSession,
    response: Response,
    request: Request,
    username_or_email: str,
    password: str,
) -> User:
    """Authenticate and create a session. Sets cookie on response."""
    # Look up by username or email
    result = await db.execute(
        select(User).where(
            (User.username == username_or_email)
            | (User.email == username_or_email.lower())
        )
    )
    user: User | None = result.scalar_one_or_none()

    if user is None or user.deleted_at is not None:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    if not argon2.verify(password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid credentials")

    token, token_hash = _generate_session_token()

    ua = request.headers.get("user-agent")
    ip = request.client.host if request.client else None

    session = Session(
        id=uuid.uuid4(),
        user_id=user.id,
        cookie_token_hash=token_hash,
        ua=ua,
        ip=ip,
        created_at=datetime.now(UTC),
        last_seen_at=datetime.now(UTC),
    )
    db.add(session)
    await db.commit()

    await _store_session_redis(token_hash, user.id, session.id)
    _set_session_cookie(response, token)
    return user


# ── Logout ────────────────────────────────────────────────────────────────────

async def logout_user(
    db: AsyncSession,
    response: Response,
    request: Request,
) -> None:
    """Revoke the current browser session only (does not affect other sessions)."""
    token = request.cookies.get(settings.session_cookie_name)
    if not token:
        return
    token_hash = _hash_token(token)
    await _revoke_session_redis(token_hash)
    await db.execute(
        delete(Session).where(Session.cookie_token_hash == token_hash)
    )
    await db.commit()
    _clear_session_cookie(response)


# ── Change password ───────────────────────────────────────────────────────────

async def change_password(
    db: AsyncSession,
    user: User,
    old_password: str,
    new_password: str,
) -> None:
    if not argon2.verify(old_password, user.password_hash):
        raise HTTPException(status_code=400, detail="Old password is incorrect")
    user.password_hash = argon2.hash(new_password)
    db.add(user)
    await db.commit()


# ── Password reset ────────────────────────────────────────────────────────────

async def reset_password(
    db: AsyncSession,
    username: str,
    recovery_code: str,
    new_password: str,
) -> str:
    """Verify recovery code, set new password, rotate recovery code. Returns new plaintext code."""
    result = await db.execute(select(User).where(User.username == username))
    user: User | None = result.scalar_one_or_none()

    if user is None or user.deleted_at is not None:
        raise HTTPException(status_code=400, detail="Invalid username or recovery code")

    if not argon2.verify(recovery_code, user.recovery_code_hash):
        raise HTTPException(status_code=400, detail="Invalid username or recovery code")

    new_code = _generate_recovery_code()
    user.password_hash = argon2.hash(new_password)
    user.recovery_code_hash = argon2.hash(new_code)
    db.add(user)
    await db.commit()
    return new_code


# ── List sessions ─────────────────────────────────────────────────────────────

async def list_sessions(db: AsyncSession, user: User) -> list[Session]:
    result = await db.execute(
        select(Session).where(Session.user_id == user.id).order_by(Session.last_seen_at.desc())
    )
    return list(result.scalars().all())


# ── Revoke session by id ──────────────────────────────────────────────────────

async def revoke_session_by_id(
    db: AsyncSession,
    user: User,
    session_id: uuid.UUID,
) -> None:
    result = await db.execute(
        select(Session).where(Session.id == session_id, Session.user_id == user.id)
    )
    session: Session | None = result.scalar_one_or_none()
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")

    await _revoke_session_redis(session.cookie_token_hash)
    await db.delete(session)
    await db.commit()


# ── Delete account ────────────────────────────────────────────────────────────

async def delete_account(
    db: AsyncSession,
    response: Response,
    user: User,
) -> None:
    """Soft-delete user and revoke all sessions."""
    # Revoke all Redis sessions
    result = await db.execute(select(Session).where(Session.user_id == user.id))
    sessions = result.scalars().all()
    redis = get_redis()
    pipe = redis.pipeline()
    for s in sessions:
        pipe.delete(f"sess:{s.cookie_token_hash}")
    await pipe.execute()

    # Remove all session rows
    await db.execute(delete(Session).where(Session.user_id == user.id))

    # Delete all rooms owned by this user
    await purge_owned_rooms(db, user.id)

    # Soft-delete user
    user.deleted_at = datetime.now(UTC)
    db.add(user)
    await db.commit()

    _clear_session_cookie(response)
