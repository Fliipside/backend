from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.customer import Customer, CustomerDeal


async def create_customer(
        session: AsyncSession,
        *,
        owner_user_id: UUID,
        company_name: str,
        industry: str | None,
        name: str,
        department: str | None,
        title: str | None,
        phone: str | None = None,
        email: str | None = None,
        stage: str = "relationship",
        extra: dict[str, str] | None = None,
) -> Customer:
    customer = Customer(
        owner_user_id=owner_user_id,
        company_name=company_name,
        industry=industry,
        name=name,
        department=department,
        title=title,
        phone=phone,
        email=email,
        stage=stage,
        extra=extra or {},
    )
    session.add(customer)
    await session.flush()
    # Load the values the database filled in (create_at, update_at).
    await session.refresh(customer)
    return customer


async def list_user_customers(
        session: AsyncSession,
        owner_user_id: UUID,
) -> list[Customer]:
    result = await session.execute(
        select(Customer)
        .where(Customer.owner_user_id == owner_user_id)
        # id breaks ties between customers created at the same moment.
        .order_by(Customer.create_at.desc(), Customer.id.desc())
    )
    return list(result.scalars())


async def get_user_customer(
        session: AsyncSession,
        *,
        customer_id: int,
        owner_user_id: UUID,
) -> Customer | None:
    result = await session.execute(
        select(Customer).where(
            Customer.id == customer_id,
            Customer.owner_user_id == owner_user_id,
        )
    )
    return result.scalar_one_or_none()


async def update_customer(
        session: AsyncSession,
        customer: Customer,
        changes: dict[str, Any],
) -> Customer:
    for field, value in changes.items():
        setattr(customer, field, value)
    await session.flush()
    # update_at is set by the database, so read it back.
    await session.refresh(customer)
    return customer


async def delete_customer(session: AsyncSession, customer: Customer) -> None:
    # The database removes the deals too (ON DELETE CASCADE); deleting them here keeps that
    # true where foreign keys are not enforced, as in the SQLite test database.
    await session.execute(delete(CustomerDeal).where(CustomerDeal.customer_id == customer.id))
    await session.delete(customer)
    await session.flush()


async def create_deal(
        session: AsyncSession,
        *,
        customer_id: int,
        owner_user_id: UUID,
        outcome: str,
        amount: int | None,
        reason: str | None,
        closed_on: date | None,
) -> CustomerDeal:
    deal = CustomerDeal(
        customer_id=customer_id,
        owner_user_id=owner_user_id,
        outcome=outcome,
        amount=amount,
        reason=reason,
        closed_on=closed_on,
    )
    session.add(deal)
    await session.flush()
    await session.refresh(deal)
    return deal


async def list_customer_deals(session: AsyncSession, customer_id: int) -> list[CustomerDeal]:
    result = await session.execute(
        select(CustomerDeal)
        .where(CustomerDeal.customer_id == customer_id)
        .order_by(CustomerDeal.create_at.desc(), CustomerDeal.id.desc())
    )
    return list(result.scalars())
