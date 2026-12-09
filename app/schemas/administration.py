from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictBool, StringConstraints


class CompanyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                           max_length=100, pattern=r"^[^\x00]+$")]


class CompanyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str


class CompanyMembershipUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_company_admin: StrictBool


class CompanyMember(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    nickname: str
    company_id: UUID
    is_company_admin: bool
    is_active: bool


class CompanyMembers(BaseModel):
    items: list[CompanyMember]
    next_cursor: UUID | None
