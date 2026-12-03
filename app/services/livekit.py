import json
import secrets
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
from redis.asyncio import Redis

from app.core.config import Settings
from app.core.errors import (
    InvalidRequestError,
    MeetingNotFoundError,
    ServiceNotConfiguredError,
)
from app.models.user import User
from app.schemas.livekit import (
    INVITE_CODE_LENGTH,
    LiveKitTokenRequest,
    LiveKitTokenResponse,
    MeetingCreateResponse,
    MeetingJoinRequest,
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

    # 방 이름은 추측할 수 없게 서버가 만든다. 초대코드를 모르면 들어올 수 없다.
    room_name = f"meeting-{uuid4().hex}"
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
