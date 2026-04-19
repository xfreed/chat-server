import hashlib
import json
import uuid

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.core.database import get_db
from src.core.redis import get_redis
from src.models.user import User


async def get_current_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> User:
    token = request.cookies.get(settings.session_cookie_name)
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")

    token_hash = hashlib.sha256(token.encode()).hexdigest()
    redis = get_redis()
    data = await redis.get(f"sess:{token_hash}")
    if not data:
        raise HTTPException(status_code=401, detail="Session expired or invalid")

    # Refresh TTL on each request
    await redis.expire(f"sess:{token_hash}", settings.session_ttl_seconds)

    payload = json.loads(data)
    user = await db.get(User, uuid.UUID(payload["user_id"]))
    if user is None or user.deleted_at is not None:
        raise HTTPException(status_code=401, detail="Not authenticated")

    return user


async def require_auth(user: User = Depends(get_current_user)) -> User:
    """Alias for get_current_user; use when you want to be explicit."""
    return user
