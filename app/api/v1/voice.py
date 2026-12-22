from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status

from app.api.deps import (
    AIClientDep,
    CurrentUser,
    DbSession,
    SettingsDep,
    StorageDep,
    get_voice_analysis_queue,
)
from app.clients.job_queue import RedisJobQueue
from app.schemas.response import ApiResponse
from app.schemas.voice import (
    VoiceAnalysisCreateResponse,
    VoiceAnalysisListResponse,
    VoiceAnalysisResponse,
    VoiceEnrollResponse,
)
from app.services.voice import (
    create_voice_analysis,
    enroll_voice,
    get_voice_analysis,
    list_voice_analyses,
)

router = APIRouter()


@router.post("/enroll", response_model=ApiResponse[VoiceEnrollResponse])
async def enroll(
    file: Annotated[UploadFile, File()],
    user: CurrentUser,
    session: DbSession,
    ai_client: AIClientDep,
    settings: SettingsDep,
) -> ApiResponse[VoiceEnrollResponse]:
    result = await enroll_voice(file, user, session, ai_client, settings)
    return ApiResponse[VoiceEnrollResponse].ok(data=result)


@router.post(
    "/analyses",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ApiResponse[VoiceAnalysisCreateResponse],
)
async def create_analysis(
    file: Annotated[UploadFile, File()],
    user: CurrentUser,
    session: DbSession,
    storage: StorageDep,
    queue: Annotated[RedisJobQueue, Depends(get_voice_analysis_queue)],
    settings: SettingsDep,
    # Read as plain text and checked in the service, so a bad value is a 400
    # with a message that names the field.
    customer_id: Annotated[str | None, Form()] = None,
    kind: Annotated[str | None, Form()] = None,
    title: Annotated[str | None, Form()] = None,
    occurred_at: Annotated[str | None, Form()] = None,
) -> ApiResponse[VoiceAnalysisCreateResponse]:
    result = await create_voice_analysis(
        file,
        user,
        session,
        storage,
        queue,
        settings,
        customer_id=customer_id,
        kind=kind,
        title=title,
        occurred_at=occurred_at,
    )
    return ApiResponse[VoiceAnalysisCreateResponse].ok(
        data=result,
        code="ACCEPTED",
        message="음성 분석 작업이 등록되었습니다.",
    )


@router.get(
    "/analyses",
    response_model=ApiResponse[VoiceAnalysisListResponse],
)
async def list_analyses(
    response: Response,
    user: CurrentUser,
    session: DbSession,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    # customers.id is a 32-bit integer.
    customer_id: Annotated[int | None, Query(ge=1, le=2**31 - 1)] = None,
) -> ApiResponse[VoiceAnalysisListResponse]:
    response.headers["Cache-Control"] = "no-store"
    result = await list_voice_analyses(
        user,
        session,
        page=page,
        size=size,
        customer_id=customer_id,
    )
    return ApiResponse[VoiceAnalysisListResponse].ok(data=result)


@router.get(
    "/analyses/{job_id}",
    response_model=ApiResponse[VoiceAnalysisResponse],
)
async def get_analysis(
    job_id: UUID,
    user: CurrentUser,
    session: DbSession,
) -> ApiResponse[VoiceAnalysisResponse]:
    result = await get_voice_analysis(job_id, user, session)
    return ApiResponse[VoiceAnalysisResponse].ok(data=result)
