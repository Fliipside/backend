from uuid import UUID

from sqlalchemy import and_, delete, or_, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models.customer import Customer
from app.models.team_record import TeamRecord
from app.models.user import User
from app.schemas.team_record import TeamRecordCursor


async def lock_owner(session: AsyncSession, owner_id: UUID) -> User:
    statement = select(User).where(User.id == owner_id).with_for_update()
    return (await session.execute(statement.execution_options(populate_existing=True))).scalar_one()


def _visible_records(viewer_id: UUID):
    viewer = aliased(User)
    return (
        select(
            TeamRecord.record_id, TeamRecord.record_date, TeamRecord.content,
            TeamRecord.customer_id, TeamRecord.owner_user_id.label("owner_id"),
            Customer.company_name.label("customer_company"),
            Customer.name.label("customer_name"), User.nickname.label("owner_nickname"),
        )
        .select_from(TeamRecord)
        .join(Customer, Customer.id == TeamRecord.customer_id)
        .join(User, User.id == TeamRecord.owner_user_id)
        .join(viewer, viewer.team_id == TeamRecord.team_id)
        .where(
            viewer.id == viewer_id,
            viewer.is_active.is_(True),
            User.is_active.is_(True),
            User.team_id == TeamRecord.team_id,
            User.company_id.is_not_distinct_from(TeamRecord.company_id),
            viewer.company_id.is_not_distinct_from(TeamRecord.company_id),
        )
    )


async def list_team_records(
    session: AsyncSession, viewer_id: UUID, limit: int, cursor: TeamRecordCursor | None,
):
    statement = _visible_records(viewer_id)
    if cursor is not None:
        statement = statement.where(
            TeamRecord.record_date <= cursor.date,
            or_(
                TeamRecord.record_date < cursor.date,
                and_(
                    TeamRecord.record_date == cursor.date,
                    tuple_(TeamRecord.owner_user_id, TeamRecord.record_id)
                    > tuple_(cursor.owner_id, cursor.record_id),
                ),
            ),
        )
    statement = statement.order_by(
        TeamRecord.record_date.desc(), TeamRecord.owner_user_id, TeamRecord.record_id,
    ).limit(limit)
    return (await session.execute(statement)).mappings().all()


async def get_team_record(session: AsyncSession, viewer_id: UUID, owner_id: UUID, record_id: str):
    statement = _visible_records(viewer_id).add_columns(TeamRecord.transcript).where(
        TeamRecord.owner_user_id == owner_id, TeamRecord.record_id == record_id,
    )
    return (await session.execute(statement)).mappings().one_or_none()


async def withdraw_record(session: AsyncSession, owner_id: UUID, record_id: str) -> None:
    await session.execute(
        delete(TeamRecord).where(
            TeamRecord.owner_user_id == owner_id, TeamRecord.record_id == record_id,
        ),
    )


async def assign_legacy_records_to_company(
    session: AsyncSession, owner_id: UUID, team_id: UUID, company_id: UUID,
) -> None:
    await session.execute(
        update(TeamRecord).where(
            TeamRecord.owner_user_id == owner_id,
            TeamRecord.team_id == team_id,
            TeamRecord.company_id.is_(None),
        ).values(company_id=company_id),
    )

    
async def list_shared_record_ids(session: AsyncSession, viewer_id: UUID):
    """(owner_id, record_id) of teammates' records the viewer may see, all pages."""
    statement = _visible_records(viewer_id).with_only_columns(
        TeamRecord.owner_user_id.label("owner_id"), TeamRecord.record_id,
    ).where(TeamRecord.owner_user_id != viewer_id)
    return (await session.execute(statement)).mappings().all()
