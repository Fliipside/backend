from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, CustomerNotFoundError, InactiveUserError
from app.models.team_record import TeamRecord
from app.models.user import User
from app.repositories.customer import get_user_customer
from app.repositories.team_record import list_team_records, lock_owner, withdraw_record
from app.schemas.team_record import TeamRecordListResponse, TeamRecordRequest, TeamRecordResponse


async def list_records(user: User, session: AsyncSession) -> TeamRecordListResponse:
    rows = await list_team_records(session, user.id)
    return TeamRecordListResponse(
        team_member=user.team_id is not None,
        records=[
            TeamRecordResponse(
                **record.content,
                customer_id=customer.id,
                date=record.record_date,
                record_id=record.record_id,
                owner_id=owner.id,
                owned_by_me=owner.id == user.id,
                owner_nickname=owner.nickname,
                customer_company=customer.company_name,
                customer_name=customer.name,
            )
            for record, customer, owner in rows
        ],
    )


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
    await session.merge(TeamRecord(
        owner_user_id=owner.id,
        record_id=record_id,
        team_id=owner.team_id,
        customer_id=customer.id,
        record_date=payload.date,
        content=payload.model_dump(mode="json", exclude={"date", "customer_id"}),
    ))
    await session.commit()


async def unpublish_record(record_id: str, user: User, session: AsyncSession) -> None:
    await lock_owner(session, user.id)
    await withdraw_record(session, user.id, record_id)
    await session.commit()
