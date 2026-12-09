from typing import Annotated

from fastapi import APIRouter, Depends, Path, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.db.session import get_db_session
from app.models.user import User
from app.schemas.response import ApiResponse
from app.schemas.team_record import TeamRecordListResponse, TeamRecordRequest
from app.services.team_record import list_records, publish_record, unpublish_record


router = APIRouter()
RecordId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,100}$")]


@router.get("", response_model=ApiResponse[TeamRecordListResponse])
async def list_all(
    response: Response,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ApiResponse[TeamRecordListResponse]:
    response.headers["Cache-Control"] = "no-store"
    return ApiResponse[TeamRecordListResponse].ok(data=await list_records(user, session))


@router.put("/{record_id}", response_model=ApiResponse[None])
async def publish(
    record_id: RecordId,
    payload: TeamRecordRequest,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ApiResponse[None]:
    await publish_record(record_id, payload, user, session)
    return ApiResponse[None].ok()


@router.delete("/{record_id}", response_model=ApiResponse[None])
async def unpublish(
    record_id: RecordId,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ApiResponse[None]:
    await unpublish_record(record_id, user, session)
    return ApiResponse[None].ok()
