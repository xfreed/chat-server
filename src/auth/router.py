import uuid

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth import service
from src.auth.dependencies import get_current_user
from src.auth.schemas import (
    ChangePasswordRequest,
    LoginRequest,
    LoginResponse,
    MeResponse,
    RegisterRequest,
    RegisterResponse,
    ResetPasswordRequest,
    ResetPasswordResponse,
    SessionInfo,
)
from src.core.database import get_db
from src.models.user import User

router = APIRouter(prefix="/api", tags=["auth"])


@router.get("/me", response_model=MeResponse)
async def get_me(
    current_user: User = Depends(get_current_user),
) -> MeResponse:
    return MeResponse(id=current_user.id, username=current_user.username, email=current_user.email)


@router.post("/register", response_model=RegisterResponse, status_code=201)
async def register(
    body: RegisterRequest,
    db: AsyncSession = Depends(get_db),
) -> RegisterResponse:
    _user, recovery_code = await service.register_user(
        db,
        email=body.email,
        username=body.username,
        password=body.password,
    )
    return RegisterResponse(recovery_code=recovery_code)


@router.post("/login", response_model=LoginResponse)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> LoginResponse:
    user = await service.login_user(
        db,
        response=response,
        request=request,
        username_or_email=body.username_or_email,
        password=body.password,
    )
    return LoginResponse(user_id=user.id, username=user.username)


@router.post("/logout", status_code=204)
async def logout(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> None:
    await service.logout_user(db, response=response, request=request)


@router.post("/password/change", status_code=204)
async def change_password(
    body: ChangePasswordRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    await service.change_password(
        db,
        user=current_user,
        old_password=body.old_password,
        new_password=body.new_password,
    )


@router.post("/password/reset", response_model=ResetPasswordResponse)
async def reset_password(
    body: ResetPasswordRequest,
    db: AsyncSession = Depends(get_db),
) -> ResetPasswordResponse:
    new_code = await service.reset_password(
        db,
        username=body.username,
        recovery_code=body.recovery_code,
        new_password=body.new_password,
    )
    return ResetPasswordResponse(new_recovery_code=new_code)


@router.get("/sessions", response_model=list[SessionInfo])
async def get_sessions(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[SessionInfo]:
    sessions = await service.list_sessions(db, current_user)
    return [SessionInfo.model_validate(s) for s in sessions]


@router.delete("/sessions/{session_id}", status_code=204)
async def revoke_session(
    session_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    await service.revoke_session_by_id(db, current_user, session_id)


@router.delete("/account", status_code=204)
async def delete_account(
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    await service.delete_account(db, response=response, user=current_user)
