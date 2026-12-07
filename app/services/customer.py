from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import CustomerNotFoundError
from app.models.customer import Customer, CustomerDeal
from app.models.user import User
from app.repositories import customer as customer_repository
from app.schemas.customer import (
    CustomerCreateRequest,
    CustomerImportRequest,
    CustomerImportResponse,
    CustomerImportRow,
    CustomerListResponse,
    CustomerResponse,
    CustomerUpdateRequest,
    DealCreateRequest,
    DealListResponse,
    DealResponse,
    ImportSkip,
)


async def create_customer(
        payload: CustomerCreateRequest,
        user: User,
        session: AsyncSession,
) -> CustomerResponse:
    customer = await customer_repository.create_customer(
        session,
        owner_user_id=user.id,
        **payload.model_dump(),
    )
    response = _to_response(customer)
    await session.commit()
    return response


async def list_customers(user: User, session: AsyncSession) -> CustomerListResponse:
    customers = await customer_repository.list_user_customers(session, user.id)
    return CustomerListResponse(customers=[_to_response(c) for c in customers])


async def get_customer(
        customer_id: int,
        user: User,
        session: AsyncSession,
) -> CustomerResponse:
    return _to_response(await _get_user_customer(customer_id, user, session))


async def update_customer(
        customer_id: int,
        payload: CustomerUpdateRequest,
        user: User,
        session: AsyncSession,
) -> CustomerResponse:
    customer = await _get_user_customer(customer_id, user, session)
    customer = await customer_repository.update_customer(
        session,
        customer,
        payload.model_dump(exclude_unset=True),
    )
    response = _to_response(customer)
    await session.commit()
    return response


async def delete_customer(customer_id: int, user: User, session: AsyncSession) -> None:
    customer = await _get_user_customer(customer_id, user, session)
    await customer_repository.delete_customer(session, customer)
    await session.commit()


# Field names in an import row, as the person who made the sheet would call them.
_LABELS = {
    "company_name": "고객사",
    "name": "담당자",
    "industry": "업종",
    "department": "부서",
    "title": "직함",
    "phone": "연락처",
    "email": "이메일",
    "stage": "관계 단계",
    "extra": "추가 정보",
    "deal": "거래 이력",
}


def _skip_reason(error: ValidationError) -> str:
    first = error.errors()[0]
    label = _LABELS.get(str(first["loc"][0]) if first["loc"] else "", "값")
    if first["type"] in ("missing", "string_too_short"):
        # 이/가: 받침이 있는 글자 뒤에는 "이".
        last = label[-1]
        particle = "이" if "가" <= last <= "힣" and (ord(last) - 0xAC00) % 28 else "가"
        return f"{label}{particle} 비어 있어요"
    return f"{label} 값이 올바르지 않아요"


def _key(company_name: str, name: str) -> tuple[str, str]:
    return ("".join(company_name.split()).casefold(), "".join(name.split()).casefold())


def _same(a: tuple[str, str, str | None], b: tuple[str, str, str | None]) -> bool:
    # Same company and contact; when both have an email, the emails must match too,
    # so two people with one name at one company stay apart.
    return a[:2] == b[:2] and (not a[2] or not b[2] or a[2].lower() == b[2].lower())


async def import_customers(
        payload: CustomerImportRequest,
        user: User,
        session: AsyncSession,
) -> CustomerImportResponse:
    """Adds every valid row as the user's customer, in one transaction.

    A row is skipped, not the whole request, when it is invalid, matches a customer the user
    already has, or repeats an earlier row. A row with a deal also gets that won/lost record.
    """
    known = [
        (*_key(c.company_name, c.name), c.email)
        for c in await customer_repository.list_user_customers(session, user.id)
    ]
    added: list[tuple[str, str, str | None]] = []
    created: list[Customer] = []
    skipped: list[ImportSkip] = []
    for index, raw in enumerate(payload.customers):
        try:
            row = CustomerImportRow.model_validate(raw)
        except ValidationError as error:
            skipped.append(ImportSkip(index=index, reason=_skip_reason(error)))
            continue
        me = (*_key(row.company_name, row.name), row.email)
        if any(_same(me, k) for k in known):
            skipped.append(ImportSkip(index=index, reason="이미 등록된 고객이에요"))
            continue
        if any(_same(me, k) for k in added):
            skipped.append(ImportSkip(index=index, reason="파일 안에서 중복된 고객이에요"))
            continue
        customer = await customer_repository.create_customer(
            session,
            owner_user_id=user.id,
            **row.model_dump(exclude={"deal"}),
        )
        if row.deal:
            await customer_repository.create_deal(
                session,
                customer_id=customer.id,
                owner_user_id=user.id,
                **row.deal.model_dump(),
            )
        added.append(me)
        created.append(customer)
    response = CustomerImportResponse(
        created=[_to_response(c) for c in created],
        skipped=skipped,
    )
    await session.commit()
    return response


async def list_deals(customer_id: int, user: User, session: AsyncSession) -> DealListResponse:
    customer = await _get_user_customer(customer_id, user, session)
    deals = await customer_repository.list_customer_deals(session, customer.id)
    return DealListResponse(deals=[_to_deal_response(d) for d in deals])


async def create_deal(
        customer_id: int,
        payload: DealCreateRequest,
        user: User,
        session: AsyncSession,
) -> DealResponse:
    customer = await _get_user_customer(customer_id, user, session)
    deal = await customer_repository.create_deal(
        session,
        customer_id=customer.id,
        owner_user_id=user.id,
        **payload.model_dump(),
    )
    response = _to_deal_response(deal)
    await session.commit()
    return response


async def _get_user_customer(
        customer_id: int,
        user: User,
        session: AsyncSession,
) -> Customer:
    # A customer owned by someone else is reported the same way as a missing one.
    customer = await customer_repository.get_user_customer(
        session,
        customer_id=customer_id,
        owner_user_id=user.id,
    )
    if customer is None:
        raise CustomerNotFoundError
    return customer


def _to_response(customer: Customer) -> CustomerResponse:
    return CustomerResponse(
        customer_id=customer.id,
        company_name=customer.company_name,
        industry=customer.industry,
        name=customer.name,
        department=customer.department,
        title=customer.title,
        phone=customer.phone,
        email=customer.email,
        stage=customer.stage,
        extra=customer.extra or {},
        create_at=customer.create_at,
        update_at=customer.update_at,
    )


def _to_deal_response(deal: CustomerDeal) -> DealResponse:
    return DealResponse(
        deal_id=deal.id,
        customer_id=deal.customer_id,
        outcome=deal.outcome,
        amount=deal.amount,
        reason=deal.reason,
        closed_on=deal.closed_on,
        create_at=deal.create_at,
    )
