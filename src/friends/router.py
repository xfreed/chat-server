"""FastAPI router for friends and user-bans."""
import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth.dependencies import get_current_user
from src.core.database import get_db
from src.friends import service
from src.friends.schemas import FriendRequestBody, FriendshipOut, PendingRequestOut, UserBanOut
from src.models.user import User

router = APIRouter(prefix="/api", tags=["friends"])


# ── Friend requests ────────────────────────────────────────────────────────────

@router.post(
    "/friends/request",
    response_model=FriendshipOut,
    status_code=status.HTTP_201_CREATED,
)
async def send_friend_request(
    body: FriendRequestBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> FriendshipOut:
    fs = await service.send_friend_request(
        db,
        current_user=current_user,
        target_username=body.target_username,
        message=body.message,
    )
    other_id = fs.user_b if fs.user_a == current_user.id else fs.user_a
    return FriendshipOut(
        user_a=fs.user_a,
        user_b=fs.user_b,
        status=fs.status,
        requester_id=fs.requester_id,
        message=fs.message,
        created_at=fs.created_at,
        other_user_id=other_id,
    )


@router.post(
    "/friends/{requester_id}/accept",
    response_model=FriendshipOut,
)
async def accept_friend_request(
    requester_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> FriendshipOut:
    fs = await service.accept_friend_request(db, current_user=current_user, requester_id=requester_id)
    other_id = fs.user_b if fs.user_a == current_user.id else fs.user_a
    return FriendshipOut(
        user_a=fs.user_a,
        user_b=fs.user_b,
        status=fs.status,
        requester_id=fs.requester_id,
        message=fs.message,
        created_at=fs.created_at,
        other_user_id=other_id,
    )


@router.post(
    "/friends/{requester_id}/reject",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def reject_friend_request(
    requester_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    await service.reject_friend_request(db, current_user=current_user, requester_id=requester_id)


@router.delete(
    "/friends/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_friendship(
    user_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    await service.remove_friendship(db, current_user=current_user, other_user_id=user_id)


# ── Listing ────────────────────────────────────────────────────────────────────

@router.get(
    "/friends",
    response_model=list[FriendshipOut],
)
async def list_friends(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[FriendshipOut]:
    entries = await service.list_friends(db, current_user=current_user)
    return [
        FriendshipOut(
            user_a=e.user_a,
            user_b=e.user_b,
            status=e.status,
            requester_id=e.requester_id,
            message=e.message,
            created_at=e.created_at,
            other_user_id=e.other_user_id,
            other_username=e.other_username,
        )
        for e in entries
    ]


@router.get(
    "/friends/pending",
    response_model=list[PendingRequestOut],
)
async def list_pending_requests(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[PendingRequestOut]:
    entries = await service.list_pending_requests(db, current_user=current_user)
    return [
        PendingRequestOut(
            other_user_id=e.other_user_id,
            other_username=e.other_username,
            requester_id=e.requester_id,
            message=e.message,
            created_at=e.created_at,
        )
        for e in entries
    ]


# ── User-to-user bans ──────────────────────────────────────────────────────────

@router.post(
    "/users/{target_id}/ban",
    response_model=UserBanOut,
    status_code=status.HTTP_201_CREATED,
)
async def ban_user(
    target_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> UserBanOut:
    ban = await service.ban_user(db, current_user=current_user, target_id=target_id)
    return UserBanOut(blocked_id=ban.blocked_id, created_at=ban.created_at)


@router.delete(
    "/users/{target_id}/ban",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def unban_user(
    target_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    await service.unban_user(db, current_user=current_user, target_id=target_id)
