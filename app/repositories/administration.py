from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models.user import User


async def lock_member(session: AsyncSession, user_id: UUID) -> User | None:
    statement = select(User).where(User.id == user_id).with_for_update()
    return await session.scalar(statement.execution_options(populate_existing=True))


async def lock_members(session: AsyncSession, *user_ids: UUID) -> dict[UUID, User]:
    statement = select(User).where(User.id.in_(user_ids)).order_by(User.id).with_for_update()
    users = await session.scalars(statement.execution_options(populate_existing=True))
    return {user.id: user for user in users}


async def list_company_members(
    session: AsyncSession, actor_id: UUID, limit: int, cursor: UUID | None,
) -> list[User]:
    actor = aliased(User)
    statement = (
        select(User)
        .join(actor, actor.company_id == User.company_id)
        .where(actor.id == actor_id, actor.is_active.is_(True), actor.is_company_admin.is_(True))
        .order_by(User.id)
        .limit(limit)
    )
    if cursor is not None:
        statement = statement.where(User.id > cursor)
    return list(await session.scalars(statement))
