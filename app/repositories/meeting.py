from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.customer import Customer
from app.models.meeting import Meeting
from app.schemas.livekit import MeetingStatus


async def create_meeting(
        session: AsyncSession,
        *,
        owner_user_id: UUID,
        customer_id: int | None,
        title: str,
        scheduled_at: datetime,
        started_at: datetime | None = None,
        ended_at: datetime | None = None,
        meeting_id: UUID | None = None,
) -> Meeting:
    meeting = Meeting(
        id=meeting_id,
        owner_user_id=owner_user_id,
        customer_id=customer_id,
        title=title,
        scheduled_at=scheduled_at,
        started_at=started_at,
        ended_at=ended_at,
    )
    session.add(meeting)
    await session.flush()
    return meeting


async def get_user_meeting(
        session: AsyncSession,
        *,
        meeting_id: UUID,
        owner_user_id: UUID,
        for_update: bool = False,
) -> Meeting | None:
    statement = select(Meeting).where(
        Meeting.id == meeting_id,
        Meeting.owner_user_id == owner_user_id,
    )
    if for_update:
        statement = statement.with_for_update()
    return (await session.execute(statement)).scalar_one_or_none()


async def get_meeting_summary(session: AsyncSession, meeting_id: UUID) -> RowMapping:
    return (await session.execute(_summary_select().where(Meeting.id == meeting_id))).mappings().one()


async def list_user_meetings(
        session: AsyncSession,
        *,
        owner_user_id: UUID,
        status: MeetingStatus,
        now: datetime,
        offset: int,
        limit: int,
) -> tuple[list[RowMapping], int]:
    """Return one page of the user's meetings in the given status, and the total count.

    upcoming: not ended and not yet due, soonest first.
    past: ended or already due, latest first.
    """
    if status is MeetingStatus.UPCOMING:
        condition = and_(Meeting.ended_at.is_(None), Meeting.scheduled_at >= now)
        # id breaks ties so pages do not repeat or skip rows.
        order = (Meeting.scheduled_at.asc(), Meeting.id.asc())
    else:
        condition = or_(Meeting.ended_at.is_not(None), Meeting.scheduled_at < now)
        order = (Meeting.scheduled_at.desc(), Meeting.id.desc())
    conditions = (Meeting.owner_user_id == owner_user_id, condition)

    total = (
        await session.execute(select(func.count()).select_from(Meeting).where(*conditions))
    ).scalar_one()
    rows = (
        await session.execute(
            _summary_select().where(*conditions).order_by(*order).offset(offset).limit(limit)
        )
    ).mappings().all()
    return list(rows), total


def _summary_select():
    return (
        select(
            Meeting.id.label("meeting_id"),
            Meeting.title,
            Meeting.customer_id,
            Customer.name.label("customer_name"),
            Customer.company_name.label("customer_company"),
            Meeting.scheduled_at,
            Meeting.started_at,
            Meeting.ended_at,
        )
        .select_from(Meeting)
        .outerjoin(Customer, Customer.id == Meeting.customer_id)
    )
