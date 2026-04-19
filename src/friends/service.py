"""Business logic for friends, user-bans, and DM pairs."""
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.friendship import DmPair, Friendship, UserBan
from src.models.user import User

# ── Normalization helpers ──────────────────────────────────────────────────────

def _normalize_pair(a: uuid.UUID, b: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    """Return (user_a, user_b) so that str(user_a) < str(user_b)."""
    if str(a) < str(b):
        return a, b
    return b, a


# ── Friendship helpers ─────────────────────────────────────────────────────────

async def _get_friendship(
    db: AsyncSession,
    user_a: uuid.UUID,
    user_b: uuid.UUID,
) -> Friendship | None:
    """Fetch a friendship row (already normalized pair)."""
    result = await db.execute(
        select(Friendship).where(
            and_(Friendship.user_a == user_a, Friendship.user_b == user_b)
        )
    )
    return result.scalar_one_or_none()


async def _ban_exists(
    db: AsyncSession,
    blocker: uuid.UUID,
    blocked: uuid.UUID,
) -> bool:
    result = await db.execute(
        select(UserBan).where(
            and_(UserBan.blocker_id == blocker, UserBan.blocked_id == blocked)
        )
    )
    return result.scalar_one_or_none() is not None


async def _either_ban_exists(
    db: AsyncSession,
    user_x: uuid.UUID,
    user_y: uuid.UUID,
) -> bool:
    """Returns True if either user has banned the other."""
    result = await db.execute(
        select(UserBan).where(
            or_(
                and_(UserBan.blocker_id == user_x, UserBan.blocked_id == user_y),
                and_(UserBan.blocker_id == user_y, UserBan.blocked_id == user_x),
            )
        )
    )
    return result.scalar_one_or_none() is not None


# ── Friend request flow ────────────────────────────────────────────────────────

async def send_friend_request(
    db: AsyncSession,
    current_user: User,
    target_username: str,
    message: str | None,
) -> Friendship:
    """Send a friend request to target_username."""
    if target_username == current_user.username:
        raise HTTPException(status_code=400, detail="Cannot send friend request to yourself")

    result = await db.execute(
        select(User).where(
            and_(User.username == target_username, User.deleted_at.is_(None))
        )
    )
    target = result.scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")

    user_a, user_b = _normalize_pair(current_user.id, target.id)

    existing = await _get_friendship(db, user_a, user_b)
    if existing is not None:
        if existing.status == "accepted":
            raise HTTPException(status_code=409, detail="Already friends")
        raise HTTPException(status_code=409, detail="Friend request already pending")

    if await _either_ban_exists(db, current_user.id, target.id):
        raise HTTPException(
            status_code=403,
            detail="Cannot send friend request: ban exists between users",
        )

    friendship = Friendship(
        user_a=user_a,
        user_b=user_b,
        status="pending",
        requester_id=current_user.id,
        message=message,
        created_at=datetime.now(UTC),
    )
    db.add(friendship)
    await db.commit()
    await db.refresh(friendship)
    return friendship


async def accept_friend_request(
    db: AsyncSession,
    current_user: User,
    requester_id: uuid.UUID,
) -> Friendship:
    """Current user accepts a pending request FROM requester_id."""
    user_a, user_b = _normalize_pair(current_user.id, requester_id)
    friendship = await _get_friendship(db, user_a, user_b)

    if friendship is None:
        raise HTTPException(status_code=404, detail="Friend request not found")
    if friendship.status != "pending":
        raise HTTPException(status_code=409, detail="Request is not in pending state")
    if friendship.requester_id != requester_id:
        raise HTTPException(
            status_code=403,
            detail="You are not the recipient of this request",
        )

    friendship.status = "accepted"
    await db.commit()
    await db.refresh(friendship)
    return friendship


async def reject_friend_request(
    db: AsyncSession,
    current_user: User,
    requester_id: uuid.UUID,
) -> None:
    """Current user rejects a pending request FROM requester_id."""
    user_a, user_b = _normalize_pair(current_user.id, requester_id)
    friendship = await _get_friendship(db, user_a, user_b)

    if friendship is None:
        raise HTTPException(status_code=404, detail="Friend request not found")
    if friendship.status != "pending":
        raise HTTPException(status_code=409, detail="Request is not in pending state")
    if friendship.requester_id != requester_id:
        raise HTTPException(
            status_code=403,
            detail="You are not the recipient of this request",
        )

    await db.delete(friendship)
    await db.commit()


async def remove_friendship(
    db: AsyncSession,
    current_user: User,
    other_user_id: uuid.UUID,
) -> None:
    """Remove an accepted friendship (either side can call this)."""
    user_a, user_b = _normalize_pair(current_user.id, other_user_id)
    friendship = await _get_friendship(db, user_a, user_b)

    if friendship is None:
        raise HTTPException(status_code=404, detail="Friendship not found")

    await db.delete(friendship)
    await db.commit()


# ── Listing helpers ────────────────────────────────────────────────────────────

@dataclass
class FriendEntry:
    user_a: uuid.UUID
    user_b: uuid.UUID
    status: str
    requester_id: uuid.UUID
    message: str | None
    created_at: datetime
    other_user_id: uuid.UUID
    other_username: str | None


async def list_friends(
    db: AsyncSession,
    current_user: User,
) -> list[FriendEntry]:
    """List all accepted friends of the current user."""
    result = await db.execute(
        select(Friendship, User).join(
            User,
            or_(
                and_(
                    Friendship.user_a == current_user.id,
                    User.id == Friendship.user_b,
                ),
                and_(
                    Friendship.user_b == current_user.id,
                    User.id == Friendship.user_a,
                ),
            ),
        ).where(
            and_(
                Friendship.status == "accepted",
                or_(
                    Friendship.user_a == current_user.id,
                    Friendship.user_b == current_user.id,
                ),
                User.deleted_at.is_(None),
            )
        )
    )
    rows = result.all()

    entries: list[FriendEntry] = []
    for fs, other in rows:
        other_id = fs.user_b if fs.user_a == current_user.id else fs.user_a
        entries.append(
            FriendEntry(
                user_a=fs.user_a,
                user_b=fs.user_b,
                status=fs.status,
                requester_id=fs.requester_id,
                message=fs.message,
                created_at=fs.created_at,
                other_user_id=other_id,
                other_username=other.username,
            )
        )
    return entries


@dataclass
class PendingEntry:
    other_user_id: uuid.UUID
    other_username: str
    requester_id: uuid.UUID
    message: str | None
    created_at: datetime


async def list_pending_requests(
    db: AsyncSession,
    current_user: User,
) -> list[PendingEntry]:
    """List all pending friend requests involving the current user (both directions)."""
    from sqlalchemy.orm import aliased

    OtherUser = aliased(User)
    result = await db.execute(
        select(Friendship, OtherUser)
        .join(
            OtherUser,
            or_(
                and_(
                    Friendship.user_a == current_user.id,
                    OtherUser.id == Friendship.user_b,
                ),
                and_(
                    Friendship.user_b == current_user.id,
                    OtherUser.id == Friendship.user_a,
                ),
            ),
        )
        .where(
            and_(
                Friendship.status == "pending",
                or_(
                    Friendship.user_a == current_user.id,
                    Friendship.user_b == current_user.id,
                ),
                OtherUser.deleted_at.is_(None),
            )
        )
    )
    rows = result.all()

    return [
        PendingEntry(
            other_user_id=other.id,
            other_username=other.username,
            requester_id=fs.requester_id,
            message=fs.message,
            created_at=fs.created_at,
        )
        for fs, other in rows
    ]


# ── User-to-user ban ───────────────────────────────────────────────────────────

async def ban_user(
    db: AsyncSession,
    current_user: User,
    target_id: uuid.UUID,
) -> UserBan:
    """Ban target_id. Removes any existing friendship."""
    if target_id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot ban yourself")

    # Verify target exists
    target = await db.get(User, target_id)
    if target is None or target.deleted_at is not None:
        raise HTTPException(status_code=404, detail="User not found")

    already = await _ban_exists(db, current_user.id, target_id)
    if already:
        raise HTTPException(status_code=409, detail="User already banned")

    # Remove friendship if it exists
    user_a, user_b = _normalize_pair(current_user.id, target_id)
    friendship = await _get_friendship(db, user_a, user_b)
    if friendship is not None:
        await db.delete(friendship)

    ban = UserBan(
        blocker_id=current_user.id,
        blocked_id=target_id,
        created_at=datetime.now(UTC),
    )
    db.add(ban)
    await db.commit()
    await db.refresh(ban)
    return ban


async def unban_user(
    db: AsyncSession,
    current_user: User,
    target_id: uuid.UUID,
) -> None:
    """Remove a ban placed by current_user on target_id."""
    result = await db.execute(
        select(UserBan).where(
            and_(
                UserBan.blocker_id == current_user.id,
                UserBan.blocked_id == target_id,
            )
        )
    )
    ban = result.scalar_one_or_none()
    if ban is None:
        raise HTTPException(status_code=404, detail="Ban not found")

    await db.delete(ban)
    await db.commit()


# ── DM eligibility & pair management (consumed by Phase 3A) ───────────────────

async def can_dm(
    user_a_id: uuid.UUID,
    user_b_id: uuid.UUID,
    db: AsyncSession,
) -> bool:
    """Returns True if user_a and user_b can exchange DMs.

    Conditions:
    - Both users exist and are not soft-deleted.
    - They have an accepted friendship.
    - Neither side has banned the other.
    """
    # Check both users are alive
    user_a = await db.get(User, user_a_id)
    user_b = await db.get(User, user_b_id)
    if user_a is None or user_a.deleted_at is not None:
        return False
    if user_b is None or user_b.deleted_at is not None:
        return False

    # Check accepted friendship
    norm_a, norm_b = _normalize_pair(user_a_id, user_b_id)
    result = await db.execute(
        select(Friendship).where(
            and_(
                Friendship.user_a == norm_a,
                Friendship.user_b == norm_b,
                Friendship.status == "accepted",
            )
        )
    )
    if result.scalar_one_or_none() is None:
        return False

    # Check no ban in either direction
    return not await _either_ban_exists(db, user_a_id, user_b_id)


async def get_or_create_dm_pair(
    user_a_id: uuid.UUID,
    user_b_id: uuid.UUID,
    db: AsyncSession,
) -> DmPair:
    """Get existing DM pair or create one. Normalizes user_a < user_b."""
    norm_a, norm_b = _normalize_pair(user_a_id, user_b_id)

    result = await db.execute(
        select(DmPair).where(
            and_(DmPair.user_a == norm_a, DmPair.user_b == norm_b)
        )
    )
    pair = result.scalar_one_or_none()
    if pair is not None:
        return pair

    pair = DmPair(
        id=uuid.uuid4(),
        user_a=norm_a,
        user_b=norm_b,
    )
    db.add(pair)
    await db.commit()
    await db.refresh(pair)
    return pair
