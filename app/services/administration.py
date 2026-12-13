from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AccountNotFoundError, AppError, InactiveUserError
from app.models.administration import AdminAuditEvent, Company
from app.repositories.administration import lock_member, lock_members
from app.repositories.team_record import assign_legacy_records_to_company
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
    previous_team = member.team_id
    if previous_company != company_id or previous_admin != is_company_admin:
        if previous_company is not None and previous_company != company_id:
            member.team_id = None
        elif previous_company is None and previous_team is not None:
            await assign_legacy_records_to_company(session, user_id, previous_team, company_id)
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
                "previous_team_id": str(previous_team) if previous_team is not None else None,
                "team_id": str(member.team_id) if member.team_id is not None else None,
            },
        ))

    response = CompanyMember.model_validate(member)
    await session.commit()
    return response


async def update_team_membership(
    session: AsyncSession, actor_id: UUID, company_id: UUID, user_id: UUID,
    team_id: UUID | None, *, platform_scope: bool,
) -> CompanyMember:
    locked = await lock_members(session, actor_id, user_id)
    actor = locked.get(actor_id)
    if actor is None or not actor.is_active:
        raise InactiveUserError
    authorized = (
        actor.is_platform_admin if platform_scope
        else actor.is_company_admin and actor.company_id == company_id
    )
    if not authorized:
        raise AppError(status_code=403, code="ADMIN_FORBIDDEN", message="관리자 권한이 필요합니다.")
    if platform_scope and await session.get(Company, company_id) is None:
        raise AppError(status_code=404, code="COMPANY_NOT_FOUND", message="회사를 찾을 수 없습니다.")

    member = locked.get(user_id)
    if member is None or member.company_id != company_id:
        raise AccountNotFoundError

    previous_team = member.team_id
    if previous_team != team_id:
        member.team_id = team_id
        session.add(AdminAuditEvent(
            actor_id=actor_id,
            company_id=company_id,
            user_id=user_id,
            action="team_membership_updated",
            details={
                "previous_team_id": str(previous_team) if previous_team is not None else None,
                "team_id": str(team_id) if team_id is not None else None,
            },
        ))

    response = CompanyMember.model_validate(member)
    await session.commit()
    return response
