from datetime import date
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Path, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_ai_client, get_redis
from app.db.session import get_db_session
from app.clients.ai import AIServiceClient
from app.clients.job_queue import RedisJobQueue
from app.models.memory import MEMORY_INGEST_QUEUE
from app.models.user import User
from app.schemas.relationship import RelationshipRequest
from app.schemas.memory import MemoryJobResponse
from app.schemas.response import ApiResponse
from app.services import relationship as service

router = APIRouter()
Session = Annotated[AsyncSession, Depends(get_db_session)]
CurrentUser = Annotated[User, Depends(get_current_user)]
AI = Annotated[AIServiceClient, Depends(get_ai_client)]
CustomerId = Annotated[int, Path(ge=1, le=2**31 - 1)]


@router.post("/infer", response_model=ApiResponse[dict[str, Any]])
async def infer(
    request: RelationshipRequest, user: CurrentUser, session: Session, ai_client: AI
):
    return ApiResponse.ok(
        data=await service.infer_relationship(request, user, session, ai_client)
    )


@router.get(
    "/customers/{customer_id}/graph", response_model=ApiResponse[dict[str, Any]]
)
async def graph(
    customer_id: CustomerId,
    user: CurrentUser,
    session: Session,
    ai_client: AI,
    as_of: date | None = None,
):
    return ApiResponse.ok(
        data=await service.infer_relationship(
            RelationshipRequest(customer_id=customer_id, as_of=as_of),
            user,
            session,
            ai_client,
        )
    )


@router.get(
    "/customers/{customer_id}/timeline", response_model=ApiResponse[dict[str, Any]]
)
async def timeline(
    customer_id: CustomerId,
    user: CurrentUser,
    session: Session,
    ai_client: AI,
    as_of: date | None = None,
):
    return ApiResponse.ok(
        data=await service.timeline(customer_id, as_of, user, session, ai_client)
    )


@router.get(
    "/customers/{customer_id}/status", response_model=ApiResponse[dict[str, Any]]
)
async def status_view(customer_id: CustomerId, user: CurrentUser, session: Session):
    _, _, metadata = await service.snapshot(session, customer_id, user)
    return ApiResponse.ok(data=metadata)


@router.get("/jobs/{job_id}", response_model=ApiResponse[MemoryJobResponse])
async def job_view(job_id: UUID, user: CurrentUser, session: Session):
    return ApiResponse.ok(
        data=service.job_response(await service.owned_job(session, job_id, user))
    )


@router.post(
    "/jobs/{job_id}/retry",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ApiResponse[MemoryJobResponse],
)
async def retry(
    job_id: UUID,
    user: CurrentUser,
    session: Session,
    redis: Annotated[Any, Depends(get_redis)],
):
    queue = RedisJobQueue(redis, MEMORY_INGEST_QUEUE)
    return ApiResponse.ok(data=await service.retry_job(job_id, user, session, queue))
