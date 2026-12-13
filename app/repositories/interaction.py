from datetime import datetime
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.customer import Customer
from app.models.interaction import Interaction


async def create_interaction(
        session: AsyncSession,
        *,
        customer_id: int,
        owner_user_id: UUID,
        kind: str,
        title: str,
        occurred_at: datetime,
) -> Interaction:
    interaction = Interaction(
        customer_id=customer_id,
        owner_user_id=owner_user_id,
        kind=kind,
        title=title,
        occurred_at=occurred_at,
    )
    session.add(interaction)
    await session.flush()
    return interaction


async def list_interactions_between(
        session: AsyncSession,
        *,
        owner_user_id: UUID,
        extra_ids: list[UUID],
        start: datetime,
        end: datetime,
):
    """The owner's interactions plus the given ids, occurred_at in [start, end), with the company name."""
    statement = (
        select(Interaction, Customer.company_name)
        .join(Customer, Customer.id == Interaction.customer_id)
        .where(
            Interaction.occurred_at >= start,
            Interaction.occurred_at < end,
            or_(Interaction.owner_user_id == owner_user_id, Interaction.id.in_(extra_ids)),
        )
        .order_by(Interaction.occurred_at)
    )
    return (await session.execute(statement)).all()
