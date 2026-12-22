from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Query, Response

from app.api.deps import CurrentUser, DbSession
from app.schemas.response import ApiResponse
from app.schemas.team_record import TeamRecordListResponse, TeamRecordRequest, TeamRecordResponse
from app.services.team_record import list_records, publish_record, read_record, unpublish_record


router = APIRouter()
RecordId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,100}$")]


@router.get("", response_model=ApiResponse[TeamRecordListResponse])
async def list_all(
    response: Response,
    user: CurrentUser,
    session: DbSession,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: Annotated[str | None, Query(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9_-]+$")] = None,
) -> ApiResponse[TeamRecordListResponse]:
    response.headers["Cache-Control"] = "no-store"
    return ApiResponse[TeamRecordListResponse].ok(data=await list_records(user, session, limit, cursor))


@router.get("/{owner_id}/{record_id}", response_model=ApiResponse[TeamRecordResponse])
async def detail(
    owner_id: UUID,
    record_id: RecordId,
    response: Response,
    user: CurrentUser,
    session: DbSession,
) -> ApiResponse[TeamRecordResponse]:
    response.headers["Cache-Control"] = "no-store"
    return ApiResponse[TeamRecordResponse].ok(data=await read_record(owner_id, record_id, user, session))


@router.put("/{record_id}", response_model=ApiResponse[None])
async def publish(
    record_id: RecordId,
    payload: TeamRecordRequest,
    user: CurrentUser,
    session: DbSession,
) -> ApiResponse[None]:
    await publish_record(record_id, payload, user, session)
    return ApiResponse[None].ok()


@router.delete("/{record_id}", response_model=ApiResponse[None])
async def unpublish(
    record_id: RecordId,
    user: CurrentUser,
    session: DbSession,
) -> ApiResponse[None]:
    await unpublish_record(record_id, user, session)
    return ApiResponse[None].ok()
