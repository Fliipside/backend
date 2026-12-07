from datetime import date, datetime
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, BeforeValidator, Field, StringConstraints, model_validator


def _blank_to_none(value: object) -> object:
    # 선택 항목은 빈 문자열과 공백만 있는 값을 "없음"으로 저장한다.
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _text(max_length: int, min_length: int = 0) -> StringConstraints:
    return StringConstraints(
        strip_whitespace=True,
        min_length=min_length,
        max_length=max_length,
        # PostgreSQL은 NUL 문자(\x00)를 저장하지 못한다. 저장할 때 500이 나지 않게 검증에서 막는다.
        pattern=r"^[^\x00]*$",
    )


CompanyName = Annotated[str, _text(100, min_length=1)]
PersonName = Annotated[str, _text(50, min_length=1)]
Industry = Annotated[Annotated[str, _text(100)] | None, BeforeValidator(_blank_to_none)]
Department = Annotated[Annotated[str, _text(100)] | None, BeforeValidator(_blank_to_none)]
Title = Annotated[Annotated[str, _text(50)] | None, BeforeValidator(_blank_to_none)]
Phone = Annotated[
    Annotated[str, StringConstraints(strip_whitespace=True, max_length=30, pattern=r"^[0-9+\-\s()]*$")]
    | None,
    BeforeValidator(_blank_to_none),
]
Email = Annotated[
    Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=320, pattern=r"^[^\s@\x00]+@[^\s@\x00]+\.[^\s@\x00]+$"),
    ]
    | None,
    BeforeValidator(_blank_to_none),
]
# 관계 단계는 화면 글자가 아니라 코드로 저장한다. 화면이 관계 형성 / 제안 검토 / 협상 중으로 보여 준다.
CustomerStage = Literal["relationship", "proposal", "negotiation"]
def _distinct_extra_names(value: object) -> object:
    # 이름은 앞뒤 공백을 떼고 저장하므로 "지역"과 " 지역 "은 같은 이름이 된다. 한 값이 조용히 사라지지 않게 거부한다.
    if isinstance(value, dict):
        names = [k.strip() for k in value if isinstance(k, str)]
        if len(set(names)) != len(names):
            raise ValueError("extra names must stay distinct after trimming spaces")
    return value


# 엑셀에서 Flipside 항목에 맞지 않는 열: {열 이름: 값}.
Extra = Annotated[
    dict[Annotated[str, _text(100, min_length=1)], Annotated[str, _text(1000)]],
    Field(max_length=50),
    BeforeValidator(_distinct_extra_names),
]

_REQUIRED_FIELDS = ("company_name", "name")
# 비울 수 없는 선택 항목: 단계는 항상 셋 중 하나, 추가 정보는 없으면 빈 묶음.
_NOT_NULL_FIELDS = (*_REQUIRED_FIELDS, "stage", "extra")


class CustomerCreateRequest(BaseModel):
    company_name: CompanyName
    industry: Industry = None
    name: PersonName
    department: Department = None
    title: Title = None
    phone: Phone = None
    email: Email = None
    stage: CustomerStage = "relationship"
    extra: Extra = Field(default_factory=dict)


class CustomerUpdateRequest(BaseModel):
    """Only the fields present in the body are changed."""

    company_name: CompanyName | None = None
    industry: Industry = None
    name: PersonName | None = None
    department: Department = None
    title: Title = None
    phone: Phone = None
    email: Email = None
    stage: CustomerStage | None = None
    # 보내면 추가 정보 전체를 이 값으로 바꾼다.
    extra: Extra | None = None

    @model_validator(mode="after")
    def reject_null_for_required_fields(self) -> Self:
        # 선택 항목은 null로 비울 수 있지만 필수 항목, 단계, 추가 정보는 비울 수 없다.
        for field in _NOT_NULL_FIELDS:
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} must not be null")
        return self


class CustomerResponse(BaseModel):
    customer_id: int
    company_name: str
    industry: str | None
    name: str
    department: str | None
    title: str | None
    phone: str | None
    email: str | None
    stage: CustomerStage
    extra: dict[str, str]
    create_at: datetime
    update_at: datetime


class CustomerListResponse(BaseModel):
    customers: list[CustomerResponse]


# 거래 결과도 코드로 저장한다: 수주 won, 실패 lost.
DealOutcome = Literal["won", "lost"]
Reason = Annotated[Annotated[str, _text(500)] | None, BeforeValidator(_blank_to_none)]


class DealCreateRequest(BaseModel):
    outcome: DealOutcome
    # 원 단위 정수. 화면은 만 원 단위로 보여 준다.
    amount: Annotated[int, Field(ge=0, le=10**15)] | None = None
    reason: Reason = None
    closed_on: date | None = None


class DealResponse(BaseModel):
    deal_id: int
    customer_id: int
    outcome: DealOutcome
    amount: int | None
    reason: str | None
    closed_on: date | None
    create_at: datetime


class DealListResponse(BaseModel):
    deals: list[DealResponse]


MAX_IMPORT_ROWS = 1000


class CustomerImportRow(CustomerCreateRequest):
    """One row of an import: a customer and, when the sheet had one, a won or lost deal."""

    deal: DealCreateRequest | None = None


class CustomerImportRequest(BaseModel):
    # 줄마다 따로 검사해 잘못된 줄만 건너뛰므로, 요청 전체는 느슨하게 받는다.
    # 각 줄의 모양은 CustomerImportRow다.
    customers: Annotated[list[dict[str, Any]], Field(min_length=1, max_length=MAX_IMPORT_ROWS)]


class ImportSkip(BaseModel):
    index: int  # customers 배열에서의 위치(0부터)
    reason: str


class CustomerImportResponse(BaseModel):
    created: list[CustomerResponse]
    skipped: list[ImportSkip]
