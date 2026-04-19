import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth.dependencies import get_current_user
from src.core.database import get_db
from src.models.user import User
from src.rooms import moderation, service
from src.rooms.schemas import (
    BanRequest,
    RoleUpdateRequest,
    RoomBanResponse,
    RoomCreate,
    RoomInvitationResponse,
    RoomInviteRequest,
    RoomMemberResponse,
    RoomResponse,
)

router = APIRouter(prefix="/api/rooms", tags=["rooms"])


# ---------------------------------------------------------------------------
# Room management
# ---------------------------------------------------------------------------


@router.post("", response_model=RoomResponse, status_code=201)
async def create_room(
    body: RoomCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> RoomResponse:
    room = await service.create_room(
        db,
        name=body.name,
        description=body.description,
        visibility=body.visibility,
        owner=current_user,
    )
    count = await service.get_member_count(db, room.id)
    return RoomResponse(
        id=room.id,
        name=room.name,
        description=room.description,
        visibility=room.visibility,
        owner_id=room.owner_id,
        created_at=room.created_at,
        member_count=count,
    )


@router.get("/public", response_model=list[RoomResponse])
async def list_public_rooms(
    q: str | None = Query(default=None, description="Search by name"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
) -> list[RoomResponse]:
    rows = await service.list_public_rooms(db, q=q, limit=limit, offset=offset)
    return [
        RoomResponse(
            id=room.id,
            name=room.name,
            description=room.description,
            visibility=room.visibility,
            owner_id=room.owner_id,
            created_at=room.created_at,
            member_count=count,
        )
        for room, count in rows
    ]


@router.get("/mine", response_model=list[RoomResponse])
async def list_my_rooms(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[RoomResponse]:
    rows = await service.list_user_rooms(db, current_user.id)
    return [
        RoomResponse(
            id=room.id,
            name=room.name,
            description=room.description,
            visibility=room.visibility,
            owner_id=room.owner_id,
            created_at=room.created_at,
            member_count=count,
        )
        for room, count in rows
    ]


@router.post("/{room_id}/join", response_model=RoomMemberResponse, status_code=201)
async def join_room(
    room_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> RoomMemberResponse:
    room = await service.get_room_or_404(db, room_id)
    member = await service.join_room(db, room=room, user=current_user)
    return RoomMemberResponse(
        user_id=member.user_id,
        username=current_user.username,
        role=member.role,
        joined_at=member.joined_at,
    )


@router.post("/{room_id}/leave", status_code=204)
async def leave_room(
    room_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    room = await service.get_room_or_404(db, room_id)
    await service.leave_room(db, room=room, user=current_user)


@router.delete("/{room_id}", status_code=204)
async def delete_room(
    room_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    room = await service.get_room_or_404(db, room_id)
    await service.delete_room(db, room=room, user=current_user)


# ---------------------------------------------------------------------------
# Invitations
# ---------------------------------------------------------------------------


@router.post("/{room_id}/invite", response_model=RoomInvitationResponse, status_code=201)
async def invite_user(
    room_id: uuid.UUID,
    body: RoomInviteRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> RoomInvitationResponse:
    room = await service.get_room_or_404(db, room_id)
    invitation = await moderation.invite_user(
        db,
        room=room,
        actor=current_user,
        username=body.username,
    )
    return RoomInvitationResponse(
        id=invitation.id,
        room_id=invitation.room_id,
        invited_user_id=invitation.invited_user_id,
        invited_by=invitation.invited_by,
        created_at=invitation.created_at,
        accepted_at=invitation.accepted_at,
    )


# ---------------------------------------------------------------------------
# Moderation
# ---------------------------------------------------------------------------


@router.post(
    "/{room_id}/admin/members/{user_id}/ban",
    response_model=RoomBanResponse,
    status_code=201,
)
async def ban_member(
    room_id: uuid.UUID,
    user_id: uuid.UUID,
    body: BanRequest | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> RoomBanResponse:
    room = await service.get_room_or_404(db, room_id)
    target_result = await db.get(User, user_id)
    if target_result is None:
        raise HTTPException(status_code=404, detail="User not found")

    ban = await moderation.ban_member(
        db,
        room=room,
        actor=current_user,
        target_user_id=user_id,
    )
    return RoomBanResponse(
        user_id=ban.user_id,
        username=target_result.username,
        banned_by=ban.banned_by,
        banned_at=ban.banned_at,
    )


@router.delete("/{room_id}/admin/bans/{user_id}", status_code=204)
async def unban_member(
    room_id: uuid.UUID,
    user_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    room = await service.get_room_or_404(db, room_id)
    await moderation.unban_member(
        db,
        room=room,
        actor=current_user,
        target_user_id=user_id,
    )


@router.post("/{room_id}/admin/members/{user_id}/role", response_model=RoomMemberResponse)
async def update_member_role(
    room_id: uuid.UUID,
    user_id: uuid.UUID,
    body: RoleUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> RoomMemberResponse:
    room = await service.get_room_or_404(db, room_id)
    target_user = await db.get(User, user_id)
    if target_user is None:
        raise HTTPException(status_code=404, detail="User not found")

    member = await moderation.update_member_role(
        db,
        room=room,
        actor=current_user,
        target_user_id=user_id,
        new_role=body.role,
    )
    return RoomMemberResponse(
        user_id=member.user_id,
        username=target_user.username,
        role=member.role,
        joined_at=member.joined_at,
    )


# ---------------------------------------------------------------------------
# Read endpoints
# ---------------------------------------------------------------------------


@router.get("/{room_id}/members", response_model=list[RoomMemberResponse])
async def get_members(
    room_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[RoomMemberResponse]:
    room = await service.get_room_or_404(db, room_id)
    await service.get_member_or_403(db, room.id, current_user.id)

    rows = await moderation.list_members(db, room_id)
    return [
        RoomMemberResponse(
            user_id=member.user_id,
            username=username,
            role=member.role,
            joined_at=member.joined_at,
        )
        for member, username in rows
    ]


@router.get("/{room_id}/bans", response_model=list[RoomBanResponse])
async def get_bans(
    room_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[RoomBanResponse]:
    room = await service.get_room_or_404(db, room_id)
    await service.require_admin_or_owner(db, room.id, current_user.id)

    rows = await moderation.list_bans(db, room_id)
    return [
        RoomBanResponse(
            user_id=ban.user_id,
            username=username,
            banned_by=ban.banned_by,
            banned_at=ban.banned_at,
        )
        for ban, username in rows
    ]
