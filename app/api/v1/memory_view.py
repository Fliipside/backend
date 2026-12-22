from datetime import UTC, date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response

from app.api.deps import AIClientDep, CurrentUser, DbSession
from app.schemas.memory_view import CalendarResponse, NextActionListResponse
from app.schemas.response import ApiResponse
from app.services.memory_view import get_calendar, get_relationship_graph, list_next_actions


router = APIRouter()


def get_now() -> datetime:
    """Current time; tests override this dependency."""
    return datetime.now(UTC)


@router.get("/calendar", response_model=ApiResponse[CalendarResponse])
async def calendar(
    response: Response,
    start: Annotated[date, Query(alias="from")],
    end: Annotated[date, Query(alias="to")],
    user: CurrentUser,
    session: DbSession,
) -> ApiResponse[CalendarResponse]:
    response.headers["Cache-Control"] = "no-store"
    return ApiResponse[CalendarResponse].ok(data=await get_calendar(start, end, user, session))


@router.get("/next-actions", response_model=ApiResponse[NextActionListResponse])
async def next_actions(
    response: Response,
    user: CurrentUser,
    session: DbSession,
    now: Annotated[datetime, Depends(get_now)],
) -> ApiResponse[NextActionListResponse]:
    response.headers["Cache-Control"] = "no-store"
    return ApiResponse[NextActionListResponse].ok(data=await list_next_actions(user, session, now))


@router.get("/customers/relationship-graph", response_model=ApiResponse[dict[str, Any]])
async def relationship_graph(
    response: Response,
    company: Annotated[str, Query(min_length=1, max_length=100)],
    user: CurrentUser,
    session: DbSession,
    ai_client: AIClientDep,
) -> ApiResponse[dict[str, Any]]:
    response.headers["Cache-Control"] = "no-store"
    return ApiResponse[dict[str, Any]].ok(data=await get_relationship_graph(company, user, session, ai_client))
