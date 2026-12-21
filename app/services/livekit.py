import json
import secrets
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from uuid import UUID

import jwt
from redis.asyncio import Redis
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import (
    CustomerNotFoundError,
    InvalidRequestError,
    MeetingAlreadyEndedError,
    MeetingNotFoundError,
    ScheduledMeetingNotFoundError,
    ServiceNotConfiguredError,
)
from app.models.meeting import Meeting
from app.models.user import User
from app.repositories import customer as customer_repository
from app.repositories import meeting as meeting_repository
from app.schemas.livekit import (
    INVITE_CODE_LENGTH,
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


# 헷갈리기 쉬운 0/O, 1/I/L을 뺀 31자. 8자리면 약 8.5 × 10^11가지다.
INVITE_CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
GUEST_IDENTITY_PREFIX = "guest-"
MAX_CODE_ATTEMPTS = 5


def _invite_key(code: str) -> str:
    return f"livekit:invite:{code}"


def _ensure_configured(settings: Settings) -> None:
    if not settings.livekit_configured:
        raise ServiceNotConfiguredError("LiveKit")


def _issue(
        room_name: str,
        identity: str,
        name: str,
        settings: Settings,
) -> LiveKitTokenResponse:
    now = datetime.now(timezone.utc)
    # LiveKit access token: API 키가 발급자(iss), 시크릿으로 HS256 서명한 JWT.
    # 만료 시각은 입장할 수 있는 기한이며, 입장한 뒤의 통화 시간을 제한하지 않는다.
    claims = {
        "iss": settings.livekit_api_key,
        "sub": identity,
        "name": name,
        "nbf": now,
        "exp": now + timedelta(seconds=settings.livekit_token_expire_seconds),
        "video": {
            "room": room_name,
            "roomJoin": True,
            "canPublish": True,
            "canSubscribe": True,
            "canPublishData": True,
        },
    }
    token = jwt.encode(
        claims,
        settings.livekit_api_secret.get_secret_value(),
        algorithm="HS256",
    )
    return LiveKitTokenResponse(
        url=settings.livekit_url,
        token=token,
        room_name=room_name,
        identity=identity,
        expires_in=settings.livekit_token_expire_seconds,
    )


def create_room_token(
        payload: LiveKitTokenRequest,
        user: User,
        settings: Settings,
) -> LiveKitTokenResponse:
    _ensure_configured(settings)
    return _issue(payload.room_name, str(user.id), user.nickname, settings)


def normalize_invite_code(raw: str) -> str:
    return "".join(raw.split()).replace("-", "").upper()


def _new_invite_code() -> str:
    return "".join(
        secrets.choice(INVITE_CODE_ALPHABET) for _ in range(INVITE_CODE_LENGTH)
    )


async def create_meeting(
        redis: Redis,
        user: User,
        settings: Settings,
) -> MeetingCreateResponse:
    _ensure_configured(settings)
    return await _open_room(redis, user, settings, _new_room_name())


def _new_room_name() -> str:
    # 방 이름은 추측할 수 없게 서버가 만든다. 초대코드를 모르면 들어올 수 없다.
    return f"meeting-{uuid4().hex}"


async def _open_room(
        redis: Redis,
        user: User,
        settings: Settings,
        room_name: str,
) -> MeetingCreateResponse:
    value = json.dumps({"room_name": room_name, "host_id": str(user.id)})
    expire = settings.livekit_invite_expire_seconds
    for _ in range(MAX_CODE_ATTEMPTS):
        code = _new_invite_code()
        # NX: 이미 쓰이는 코드면 덮어쓰지 않고 다른 코드를 뽑는다.
        if await redis.set(_invite_key(code), value, ex=expire, nx=True):
            break
    else:
        raise RuntimeError("Could not allocate a unique meeting invite code")

    token = _issue(room_name, str(user.id), user.nickname, settings)
    return MeetingCreateResponse(
        **token.model_dump(),
        invite_code=code,
        invite_expires_in=expire,
    )


async def join_meeting(
        payload: MeetingJoinRequest,
        user: User | None,
        redis: Redis,
        settings: Settings,
) -> LiveKitTokenResponse:
    _ensure_configured(settings)

    code = normalize_invite_code(payload.invite_code)
    stored = await redis.get(_invite_key(code))
    if stored is None:
        raise MeetingNotFoundError
    room_name = json.loads(stored)["room_name"]

    if user is not None:
        return _issue(room_name, str(user.id), payload.name or user.nickname, settings)

    if payload.name is None:
        raise InvalidRequestError("비회원은 이름을 입력해야 합니다.")
    # 비회원은 입장할 때마다 새 identity를 받는다. 같은 identity로 다시 들어오면
    # LiveKit이 먼저 있던 연결을 끊기 때문에, 서로 다른 비회원이 부딪히지 않게 한다.
    identity = f"{GUEST_IDENTITY_PREFIX}{secrets.token_hex(8)}"
    return _issue(room_name, identity, payload.name, settings)


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def schedule_meeting(
        payload: ScheduledMeetingCreateRequest,
        user: User,
        session: AsyncSession,
) -> MeetingSummary:
    if payload.customer_id is not None:
        # A customer owned by someone else is reported the same way as a missing one.
        customer = await customer_repository.get_user_customer(
            session,
            customer_id=payload.customer_id,
            owner_user_id=user.id,
        )
        if customer is None:
            raise CustomerNotFoundError
    meeting = await meeting_repository.create_meeting(
        session,
        owner_user_id=user.id,
        customer_id=payload.customer_id,
        title=payload.title,
        # Stored in UTC so times compare the same way in every database.
        scheduled_at=payload.scheduled_at.astimezone(timezone.utc),
    )
    response = await _summary(session, meeting)
    await session.commit()
    return response


async def list_meetings(
        user: User,
        session: AsyncSession,
        *,
        status: MeetingStatus,
        page: int,
        size: int,
) -> MeetingListResponse:
    rows, total = await meeting_repository.list_user_meetings(
        session,
        owner_user_id=user.id,
        status=status,
        now=_now(),
        offset=(page - 1) * size,
        limit=size,
    )
    return MeetingListResponse(
        items=[MeetingSummary.model_validate(dict(row)) for row in rows],
        page=page,
        size=size,
        total=total,
        has_next=page * size < total,
    )


async def start_scheduled_meeting(
        meeting_id: UUID,
        user: User,
        session: AsyncSession,
        redis: Redis,
        settings: Settings,
) -> MeetingStartResponse:
    _ensure_configured(settings)
    meeting = await _get_user_meeting(meeting_id, user, session)
    if meeting.ended_at is not None:
        raise MeetingAlreadyEndedError
    # 다시 시작하면 같은 방에 새 초대코드를 발급한다. 호스트가 다시 들어오는 경우다.
    meeting.room_name = meeting.room_name or _new_room_name()
    meeting.started_at = meeting.started_at or _now()
    started_at = meeting.started_at
    result = await _open_room(redis, user, settings, meeting.room_name)
    await session.commit()
    return MeetingStartResponse(**result.model_dump(), meeting_id=meeting.id, started_at=started_at)


async def end_scheduled_meeting(
        meeting_id: UUID,
        user: User,
        session: AsyncSession,
) -> MeetingSummary:
    meeting = await _get_user_meeting(meeting_id, user, session)
    # 이미 끝난 미팅이면 처음 기록한 종료 시각을 그대로 둔다.
    meeting.ended_at = meeting.ended_at or _now()
    await session.flush()
    response = await _summary(session, meeting)
    await session.commit()
    return response


async def _get_user_meeting(meeting_id: UUID, user: User, session: AsyncSession) -> Meeting:
    # A meeting owned by someone else is reported the same way as a missing one.
    meeting = await meeting_repository.get_user_meeting(
        session,
        meeting_id=meeting_id,
        owner_user_id=user.id,
        for_update=True,
    )
    if meeting is None:
        raise ScheduledMeetingNotFoundError
    return meeting


async def _summary(session: AsyncSession, meeting: Meeting) -> MeetingSummary:
    row: RowMapping = await meeting_repository.get_meeting_summary(session, meeting.id)
    return MeetingSummary.model_validate(dict(row))
