from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.errors import AppError
from app.db.session import get_db_session
from app.models.user import User
from app.repositories.administration import list_company_members
from app.schemas.administration import (
    CompanyCreate,
    CompanyMember,
    CompanyMembers,
    CompanyMembershipUpdate,
    CompanyResponse,
    TeamMembershipUpdate,
)
from app.schemas.response import ApiResponse
from app.services import administration

platform_router = APIRouter()
company_router = APIRouter()
CurrentUser = Annotated[User, Depends(get_current_user)]
Session = Annotated[AsyncSession, Depends(get_db_session)]


def require_platform_admin(user: CurrentUser) -> User:
    if not user.is_platform_admin:
        raise AppError(status_code=403, code="ADMIN_FORBIDDEN", message="관리자 권한이 필요합니다.")
    return user


def require_company_admin(user: CurrentUser) -> User:
    if user.company_id is None or not user.is_company_admin:
        raise AppError(status_code=403, code="ADMIN_FORBIDDEN", message="관리자 권한이 필요합니다.")
    return user


PlatformAdmin = Annotated[User, Depends(require_platform_admin)]
CompanyAdmin = Annotated[User, Depends(require_company_admin)]


@platform_router.post("/companies", status_code=status.HTTP_201_CREATED)
async def create_company(
    request: CompanyCreate, actor: PlatformAdmin, session: Session,
) -> ApiResponse[CompanyResponse]:
    company = await administration.create_company(session, actor.id, request.name)
    return ApiResponse[CompanyResponse].ok(data=company)


@platform_router.put("/companies/{company_id}/members/{user_id}")
async def update_company_member(
    company_id: UUID, user_id: UUID, request: CompanyMembershipUpdate,
    actor: PlatformAdmin, session: Session,
) -> ApiResponse[CompanyMember]:
    member = await administration.update_membership(
        session, actor.id, company_id, user_id, request.is_company_admin,
    )
    return ApiResponse[CompanyMember].ok(data=member)


@company_router.get("/members")
async def get_company_members(
    actor: CompanyAdmin, session: Session,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: UUID | None = None,
) -> ApiResponse[CompanyMembers]:
    members = await list_company_members(session, actor.id, limit + 1, cursor)
    return ApiResponse[CompanyMembers].ok(data=CompanyMembers(
        items=[CompanyMember.model_validate(member) for member in members[:limit]],
        next_cursor=members[limit - 1].id if len(members) > limit else None,
    ))


@platform_router.put("/companies/{company_id}/members/{user_id}/team")
async def update_platform_member_team(
    company_id: UUID, user_id: UUID, request: TeamMembershipUpdate,
    actor: PlatformAdmin, session: Session,
) -> ApiResponse[CompanyMember]:
    member = await administration.update_team_membership(
        session, actor.id, company_id, user_id, request.team_id, platform_scope=True,
    )
    return ApiResponse[CompanyMember].ok(data=member)


@company_router.put("/members/{user_id}/team")
async def update_company_member_team(
    user_id: UUID, request: TeamMembershipUpdate, actor: CompanyAdmin, session: Session,
) -> ApiResponse[CompanyMember]:
    member = await administration.update_team_membership(
        session, actor.id, actor.company_id, user_id, request.team_id, platform_scope=False,
    )
    return ApiResponse[CompanyMember].ok(data=member)
