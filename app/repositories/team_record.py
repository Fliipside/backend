from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models.customer import Customer
from app.models.team_record import TeamRecord
from app.models.user import User


async def lock_owner(session: AsyncSession, owner_id: UUID) -> User:
    statement = select(User).where(User.id == owner_id).with_for_update()
    return (await session.execute(statement.execution_options(populate_existing=True))).scalar_one()


async def list_team_records(
    session: AsyncSession, viewer_id: UUID,
) -> list[tuple[TeamRecord, Customer, User]]:
    viewer = aliased(User)
    statement = (
        select(TeamRecord, Customer, User)
        .join(Customer, Customer.id == TeamRecord.customer_id)
        .join(User, User.id == TeamRecord.owner_user_id)
        .join(viewer, viewer.team_id == TeamRecord.team_id)
        .where(
            viewer.id == viewer_id,
            viewer.is_active.is_(True),
            User.is_active.is_(True),
            User.team_id == TeamRecord.team_id,
        )
        .order_by(TeamRecord.record_date.desc(), TeamRecord.owner_user_id, TeamRecord.record_id)
    )
    return [tuple(row) for row in (await session.execute(statement)).all()]


async def withdraw_record(session: AsyncSession, owner_id: UUID, record_id: str) -> None:
    await session.execute(
        delete(TeamRecord).where(
            TeamRecord.owner_user_id == owner_id, TeamRecord.record_id == record_id,
        ),
    )
