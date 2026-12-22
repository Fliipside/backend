from typing import Annotated

from fastapi import APIRouter, Path, status

from app.api.deps import CurrentUser, DbSession
from app.schemas.customer import (
    CustomerCreateRequest,
    CustomerImportRequest,
    CustomerImportResponse,
    CustomerListResponse,
    CustomerResponse,
    CustomerUpdateRequest,
    DealCreateRequest,
    DealListResponse,
    DealResponse,
)
from app.schemas.response import ApiResponse
from app.services.customer import (
    create_customer,
    create_deal,
    delete_customer,
    get_customer,
    import_customers,
    list_customers,
    list_deals,
    update_customer,
)

router = APIRouter()

# The column is a 32-bit integer; a larger value would fail inside PostgreSQL.
CustomerId = Annotated[int, Path(ge=1, le=2**31 - 1)]


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[CustomerResponse],
)
async def create(
    payload: CustomerCreateRequest,
    user: CurrentUser,
    session: DbSession,
) -> ApiResponse[CustomerResponse]:
    result = await create_customer(payload, user, session)
    return ApiResponse[CustomerResponse].ok(
        data=result,
        code="CREATED",
        message="고객이 등록되었습니다.",
    )


@router.get("", response_model=ApiResponse[CustomerListResponse])
async def list_all(
    user: CurrentUser,
    session: DbSession,
) -> ApiResponse[CustomerListResponse]:
    result = await list_customers(user, session)
    return ApiResponse[CustomerListResponse].ok(data=result)


@router.get("/{customer_id}", response_model=ApiResponse[CustomerResponse])
async def get(
    customer_id: CustomerId,
    user: CurrentUser,
    session: DbSession,
) -> ApiResponse[CustomerResponse]:
    result = await get_customer(customer_id, user, session)
    return ApiResponse[CustomerResponse].ok(data=result)


@router.patch("/{customer_id}", response_model=ApiResponse[CustomerResponse])
async def update(
    customer_id: CustomerId,
    payload: CustomerUpdateRequest,
    user: CurrentUser,
    session: DbSession,
) -> ApiResponse[CustomerResponse]:
    result = await update_customer(customer_id, payload, user, session)
    return ApiResponse[CustomerResponse].ok(
        data=result,
        message="고객 정보가 수정되었습니다.",
    )


@router.post("/import", response_model=ApiResponse[CustomerImportResponse])
async def import_all(
    payload: CustomerImportRequest,
    user: CurrentUser,
    session: DbSession,
) -> ApiResponse[CustomerImportResponse]:
    result = await import_customers(payload, user, session)
    return ApiResponse[CustomerImportResponse].ok(
        data=result,
        message=f"고객 {len(result.created)}명을 가져왔습니다.",
    )


@router.delete("/{customer_id}", response_model=ApiResponse[None])
async def delete(
    customer_id: CustomerId,
    user: CurrentUser,
    session: DbSession,
) -> ApiResponse[None]:
    await delete_customer(customer_id, user, session)
    return ApiResponse[None].ok(message="고객이 삭제되었습니다.")


@router.get("/{customer_id}/deals", response_model=ApiResponse[DealListResponse])
async def deals(
    customer_id: CustomerId,
    user: CurrentUser,
    session: DbSession,
) -> ApiResponse[DealListResponse]:
    result = await list_deals(customer_id, user, session)
    return ApiResponse[DealListResponse].ok(data=result)


@router.post(
    "/{customer_id}/deals",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[DealResponse],
)
async def add_deal(
    customer_id: CustomerId,
    payload: DealCreateRequest,
    user: CurrentUser,
    session: DbSession,
) -> ApiResponse[DealResponse]:
    result = await create_deal(customer_id, payload, user, session)
    return ApiResponse[DealResponse].ok(
        data=result,
        code="CREATED",
        message="거래 이력이 등록되었습니다.",
    )
