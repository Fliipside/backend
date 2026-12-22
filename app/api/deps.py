from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.clients.ai import AIServiceClient
from app.clients.email import EmailSender
from app.clients.job_queue import RedisJobQueue
from app.clients.storage import ObjectStorage
from app.core.config import Settings
from app.core.errors import AuthenticationError, InactiveUserError
from app.core.security import decode_access_token
from app.db.session import get_db_session
from app.models.user import User
from app.repositories.user import get_user_by_id
from app.services.voice import VOICE_ANALYSIS_QUEUE


bearer_scheme = HTTPBearer(auto_error=False)


def get_settings_from_app(request: Request) -> Settings:
    return request.app.state.settings


def get_redis(request: Request) -> Redis:
    client = getattr(request.app.state, "redis_client", None)
    if client is None:
        raise HTTPException(status_code=503, detail="Redis is not configured")
    return client


def get_ai_client(request: Request) -> AIServiceClient:
    client = getattr(request.app.state, "ai_client", None)
    if client is None:
        raise HTTPException(
            status_code=503,
            detail="AI service is not configured",
        )
    return client


def get_object_storage(request: Request) -> ObjectStorage:
    storage = getattr(request.app.state, "object_storage", None)
    if storage is None:
        raise HTTPException(
            status_code=503,
            detail="Object storage is not configured",
        )
    return storage


def get_db_sessionmaker(request: Request) -> async_sessionmaker[AsyncSession]:
    sessionmaker = getattr(request.app.state, "db_sessionmaker", None)
    if sessionmaker is None:
        raise HTTPException(status_code=503, detail="Database is not configured")
    return sessionmaker


def get_email_sender(request: Request) -> EmailSender:
    sender = getattr(request.app.state, "email_sender", None)
    if sender is None:
        raise HTTPException(
            status_code=503,
            detail="Email service is not configured",
        )
    return sender


# 라우터가 반복해서 선언하던 의존성
SettingsDep = Annotated[Settings, Depends(get_settings_from_app)]
RedisDep = Annotated[Redis, Depends(get_redis)]
AIClientDep = Annotated[AIServiceClient, Depends(get_ai_client)]
StorageDep = Annotated[ObjectStorage, Depends(get_object_storage)]
SessionMakerDep = Annotated[async_sessionmaker[AsyncSession], Depends(get_db_sessionmaker)]
EmailSenderDep = Annotated[EmailSender, Depends(get_email_sender)]
DbSession = Annotated[AsyncSession, Depends(get_db_session)]


def get_voice_analysis_queue(
    redis: RedisDep,
) -> RedisJobQueue:
    return RedisJobQueue(redis, VOICE_ANALYSIS_QUEUE)


async def get_current_user(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(bearer_scheme),
    ],
    settings: SettingsDep,
    session: DbSession,
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationError

    user_id = decode_access_token(credentials.credentials, settings)
    user = await get_user_by_id(session, user_id)
    if user is None:
        raise AuthenticationError("유효하지 않은 토큰입니다.")
    if not user.is_active:
        raise InactiveUserError
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


async def get_optional_user(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(bearer_scheme),
    ],
    settings: SettingsDep,
) -> User | None:
    """Return the logged-in user, or None when no Authorization header is sent.

    A header that is sent but invalid is still rejected with 401, so a member
    whose login expired is not silently treated as a guest.
    """
    if credentials is None:
        return None
    sessionmaker = get_db_sessionmaker(request)
    async with sessionmaker() as session:
        return await get_current_user(credentials, settings, session)
