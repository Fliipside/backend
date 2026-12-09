from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.administration import AdminAuditEvent, Company
from app.repositories.administration import lock_member
from app.schemas.administration import CompanyMember, CompanyResponse


async def create_company(session: AsyncSession, actor_id: UUID, name: str) -> CompanyResponse:
    company = Company(name=name)
    session.add(company)
    await session.flush()
    session.add(AdminAuditEvent(
        actor_id=actor_id,
        company_id=company.id,
        action="company_created",
        details={"name": name},
    ))
    response = CompanyResponse.model_validate(company)
    await session.commit()
    return response


async def update_membership(
    session: AsyncSession, actor_id: UUID, company_id: UUID, user_id: UUID,
    is_company_admin: bool,
) -> CompanyMember:
    if await session.get(Company, company_id) is None:
        raise AppError(status_code=404, code="COMPANY_NOT_FOUND", message="회사를 찾을 수 없습니다.")

    member = await lock_member(session, user_id)
    if member is None:
        raise AppError(status_code=404, code="ACCOUNT_NOT_FOUND", message="일치하는 회원 정보가 없습니다.")

    previous_company = member.company_id
    previous_admin = member.is_company_admin
    if previous_company != company_id or previous_admin != is_company_admin:
        if previous_company is not None and previous_company != company_id:
            member.team_id = None
        member.company_id = company_id
        member.is_company_admin = is_company_admin
        session.add(AdminAuditEvent(
            actor_id=actor_id,
            company_id=company_id,
            user_id=user_id,
            action="company_membership_updated",
            details={
                "previous_company_id": str(previous_company) if previous_company else None,
                "previous_is_company_admin": previous_admin,
                "is_company_admin": is_company_admin,
            },
        ))

    response = CompanyMember.model_validate(member)
    await session.commit()
    return response
