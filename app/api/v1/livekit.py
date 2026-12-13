from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    get_current_user,
    get_optional_user,
    get_redis,
    get_settings_from_app,
)
from app.core.config import Settings
from app.db.session import get_db_session
from app.models.user import User
from app.schemas.livekit import (
    LiveKitTokenRequest,
    LiveKitTokenResponse,
    MeetingCreateResponse,
    MeetingJoinRequest,
    MeetingListResponse,
    MeetingStartResponse,
    MeetingStatus,
    MeetingSummary,
    ScheduledMeetingCreateRequest,
)
from app.schemas.response import ApiResponse
from app.services.livekit import (
    create_meeting,
    create_room_token,
    end_scheduled_meeting,
    join_meeting,
    list_meetings,
    schedule_meeting,
    start_scheduled_meeting,
)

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


@router.post(
    "/meetings/scheduled",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[MeetingSummary],
)
async def create_scheduled_meeting(
    payload: ScheduledMeetingCreateRequest,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ApiResponse[MeetingSummary]:
    result = await schedule_meeting(payload, user, session)
    return ApiResponse[MeetingSummary].ok(
        data=result,
        code="CREATED",
        message="화상미팅이 예약되었습니다.",
    )


@router.get("/meetings", response_model=ApiResponse[MeetingListResponse])
async def list_meeting_rooms(
    response: Response,
    status: MeetingStatus,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ApiResponse[MeetingListResponse]:
    # 시간이 지나면 예정이 지난 미팅으로 옮겨 가므로 캐시하지 않는다.
    response.headers["Cache-Control"] = "no-store"
    result = await list_meetings(user, session, status=status, page=page, size=size)
    return ApiResponse[MeetingListResponse].ok(data=result)


@router.post("/meetings/{meeting_id}/start", response_model=ApiResponse[MeetingStartResponse])
async def start_meeting_room(
    meeting_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    redis: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings_from_app)],
) -> ApiResponse[MeetingStartResponse]:
    result = await start_scheduled_meeting(meeting_id, user, session, redis, settings)
    return ApiResponse[MeetingStartResponse].ok(
        data=result,
        message="화상미팅이 시작되었습니다.",
    )


@router.post("/meetings/{meeting_id}/end", response_model=ApiResponse[MeetingSummary])
async def end_meeting_room(
    meeting_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ApiResponse[MeetingSummary]:
    result = await end_scheduled_meeting(meeting_id, user, session)
    return ApiResponse[MeetingSummary].ok(
        data=result,
        message="화상미팅이 종료되었습니다.",
    )
