from uuid import UUID

from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, CustomerNotFoundError, InactiveUserError
from app.models.team_record import TeamRecord
from app.models.user import User
from app.repositories.customer import get_user_customer
from app.repositories.team_record import get_team_record, list_team_records, lock_owner, withdraw_record
from app.schemas.team_record import (
    TeamRecordCursor,
    TeamRecordListResponse,
    TeamRecordRequest,
    TeamRecordResponse,
    TeamRecordSummary,
)


def _summary_data(row: RowMapping, viewer_id: UUID) -> dict:
    return {
        **row.content,
        "customer_id": row.customer_id,
        "date": row.record_date,
        "record_id": row.record_id,
        "owner_id": row.owner_id,
        "owned_by_me": row.owner_id == viewer_id,
        "owner_nickname": row.owner_nickname,
        "customer_company": row.customer_company,
        "customer_name": row.customer_name,
    }


async def list_records(
    user: User, session: AsyncSession, limit: int, cursor: str | None,
) -> TeamRecordListResponse:
    try:
        position = TeamRecordCursor.decode(cursor) if cursor is not None else None
    except ValueError as exc:
        raise AppError(
            status_code=422, code="INVALID_REQUEST", message="요청 값이 올바르지 않습니다.",
        ) from exc

    rows = await list_team_records(session, user.id, limit + 1, position)
    page = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        last = page[-1]
        next_cursor = TeamRecordCursor(
            date=last.record_date, owner_id=last.owner_id, record_id=last.record_id,
        ).encode()
    return TeamRecordListResponse(
        team_member=user.team_id is not None,
        records=[TeamRecordSummary(**_summary_data(row, user.id)) for row in page],
        next_cursor=next_cursor,
    )


async def read_record(
    owner_id: UUID, record_id: str, user: User, session: AsyncSession,
) -> TeamRecordResponse:
    row = await get_team_record(session, user.id, owner_id, record_id)
    if row is None:
        raise AppError(
            status_code=404, code="TEAM_RECORD_NOT_FOUND", message="공유 대화 기록을 찾을 수 없습니다.",
        )
    return TeamRecordResponse(**_summary_data(row, user.id), lines=row.transcript)


async def publish_record(
    record_id: str, payload: TeamRecordRequest, user: User, session: AsyncSession,
) -> None:
    owner = await lock_owner(session, user.id)
    if not owner.is_active:
        raise InactiveUserError
    if owner.team_id is None:
        raise AppError(
            status_code=403, code="TEAM_MEMBERSHIP_REQUIRED", message="팀 소속 등록이 필요합니다.",
        )
    customer = await get_user_customer(session, customer_id=payload.customer_id, owner_user_id=owner.id)
    if customer is None:
        raise CustomerNotFoundError
    content = payload.model_dump(mode="json", exclude={"date", "customer_id"})
    transcript = content.pop("lines")
    await session.merge(TeamRecord(
        owner_user_id=owner.id,
        record_id=record_id,
        team_id=owner.team_id,
        company_id=owner.company_id,
        customer_id=customer.id,
        record_date=payload.date,
        content=content,
        transcript=transcript,
    ))
    await session.commit()


async def unpublish_record(record_id: str, user: User, session: AsyncSession) -> None:
    await lock_owner(session, user.id)
    await withdraw_record(session, user.id, record_id)
    await session.commit()
