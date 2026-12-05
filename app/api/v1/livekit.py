from typing import Annotated

from fastapi import APIRouter, Depends, status
from redis.asyncio import Redis

from app.api.deps import (
    get_current_user,
    get_optional_user,
    get_redis,
    get_settings_from_app,
)
from app.core.config import Settings
from app.models.user import User
from app.schemas.livekit import (
    LiveKitTokenRequest,
    LiveKitTokenResponse,
    MeetingCreateResponse,
    MeetingJoinRequest,
)
from app.schemas.response import ApiResponse
from app.services.livekit import create_meeting, create_room_token, join_meeting

router = APIRouter()


@router.post("/token", response_model=ApiResponse[LiveKitTokenResponse])
async def issue_token(
    payload: LiveKitTokenRequest,
    user: Annotated[User, Depends(get_current_user)],
    settings: Annotated[Settings, Depends(get_settings_from_app)],
) -> ApiResponse[LiveKitTokenResponse]:
    result = create_room_token(payload, user, settings)
    return ApiResponse[LiveKitTokenResponse].ok(
        data=result,
        message="라이브킷 토큰이 발급되었습니다.",
    )


@router.post(
    "/meetings",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[MeetingCreateResponse],
)
async def create_meeting_room(
    user: Annotated[User, Depends(get_current_user)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings_from_app)],
) -> ApiResponse[MeetingCreateResponse]:
    result = await create_meeting(redis, user, settings)
    return ApiResponse[MeetingCreateResponse].ok(
        data=result,
        code="CREATED",
        message="화상미팅이 생성되었습니다.",
    )


@router.post("/meetings/join", response_model=ApiResponse[LiveKitTokenResponse])
async def join_meeting_room(
    payload: MeetingJoinRequest,
    user: Annotated[User | None, Depends(get_optional_user)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings_from_app)],
) -> ApiResponse[LiveKitTokenResponse]:
    result = await join_meeting(payload, user, redis, settings)
    return ApiResponse[LiveKitTokenResponse].ok(
        data=result,
        message="화상미팅 입장 토큰이 발급되었습니다.",
    )
