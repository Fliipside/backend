"""Calendar, next actions and relationship graph read from customer_memories.

Own memory is shown whole. A teammate's memory is cut down to the conversations they shared
with the team (team_records.record_id = interactions.id = AI conversation id) before it is
returned or sent to ai. Anyone else's memory is never read.
"""

from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.ai import AIServiceClient
from app.core.errors import AppError, InvalidRequestError
from app.models.memory import CustomerMemory
from app.models.user import User
from app.repositories.interaction import list_interactions_between
from app.repositories.memory import list_customer_memories
from app.repositories.team_record import list_shared_record_ids
from app.schemas.memory_view import CalendarItem, CalendarResponse, NextAction, NextActionListResponse
from app.services.voice import unwrap_ai_data


# Same as ai: due dates and "today" are Korean days.
KST = ZoneInfo("Asia/Seoul")
CALENDAR_MAX_DAYS = 366


def _valid_date(value: Any) -> str | None:
    # ai keeps a due date that is not a real date ("아무때나") as text; it counts as no due date.
    try:
        return date.fromisoformat(value).isoformat() if value else None
    except (TypeError, ValueError):
        return None


def visible_state(state: dict, shown: set[str]) -> dict:
    """Only the given conversations and what belongs to them (same rule as ai visible_part)."""
    conversations = [c for c in state.get("conversations", []) if c["id"] in shown]
    shown = {c["id"] for c in conversations}
    people = []
    for p in state.get("people", []):
        appearances = [a for a in p.get("appearances", []) if a[0] in shown]
        if appearances:
            people.append({**p, "appearances": appearances,
                           "inferred_in": [c for c in p.get("inferred_in", []) if c in shown]})
    known = {p["id"] for p in people} | {"me"}
    facts = [
        {**f, "said_by": f.get("said_by") if f.get("said_by") in known else None,
         "resolved_in": f.get("resolved_in") if f.get("resolved_in") in shown else None,
         # A promise kept in a hidden conversation still looks open, as in ai.
         "status": "open" if f.get("status") == "done" and f.get("resolved_in") not in shown else f.get("status")}
        for f in state.get("facts", []) if f.get("conversation_id") in shown
    ]
    ids = {f["id"] for f in facts}
    for f in facts:
        for key in ("supersedes", "superseded_by"):
            if f.get(key) not in ids:
                f[key] = None
    return {"conversations": conversations, "people": people, "facts": facts}


async def _shared_ids(session: AsyncSession, user: User) -> dict[UUID, set[str]]:
    shared: dict[UUID, set[str]] = defaultdict(set)
    for row in await list_shared_record_ids(session, user.id):
        shared[row.owner_id].add(row.record_id)
    return shared


async def _visible_memories(
    session: AsyncSession, user: User, shared: dict[UUID, set[str]],
) -> list[tuple[CustomerMemory, dict]]:
    result = []
    for memory in await list_customer_memories(session, [user.id, *shared]):
        if memory.owner_user_id == user.id:
            result.append((memory, memory.state))
        else:
            state = visible_state(memory.state, shared[memory.owner_user_id])
            if state["conversations"]:
                result.append((memory, state))
    return result


def _open_my_promises(state: dict) -> list[dict]:
    # ai open_promises(owner="me")
    return [
        f for f in state.get("facts", [])
        if f.get("type") == "promise" and f.get("status") == "open" and f.get("owner") == "me"
        and f.get("superseded_by") is None
    ]


def _korean_day(value: datetime) -> date:
    # SQLite in tests drops the offset; stored times are UTC.
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(KST).date()


async def get_calendar(
    start_day: date, end_day: date, user: User, session: AsyncSession,
) -> CalendarResponse:
    if start_day > end_day:
        raise InvalidRequestError("from은 to보다 늦을 수 없습니다.")
    if (end_day - start_day).days >= CALENDAR_MAX_DAYS:
        raise InvalidRequestError(f"조회 기간은 {CALENDAR_MAX_DAYS}일을 넘을 수 없습니다.")

    shared = await _shared_ids(session, user)
    shared_pairs = {(owner, record_id) for owner, ids in shared.items() for record_id in ids}
    extra_ids = []
    for _, record_id in shared_pairs:
        try:
            extra_ids.append(UUID(record_id))
        except ValueError:
            pass  # a record not made from an interaction
    start = datetime.combine(start_day, time(), KST).astimezone(UTC)
    end = datetime.combine(end_day + timedelta(days=1), time(), KST).astimezone(UTC)
    items = []
    for interaction, company in await list_interactions_between(
        session, owner_user_id=user.id, extra_ids=extra_ids, start=start, end=end,
    ):
        mine = interaction.owner_user_id == user.id
        # extra_ids alone does not say whose record it was; keep only pairs the owner shared.
        if not mine and (interaction.owner_user_id, str(interaction.id)) not in shared_pairs:
            continue
        items.append(CalendarItem(
            type="interaction", id=str(interaction.id), date=_korean_day(interaction.occurred_at),
            company=company, title=interaction.title, owner_id=interaction.owner_user_id, owned_by_me=mine,
            kind=interaction.kind, occurred_at=interaction.occurred_at,
        ))

    first, last = start_day.isoformat(), end_day.isoformat()
    for memory, state in await _visible_memories(session, user, shared):
        for f in state["facts"]:
            due = _valid_date(f.get("due_at"))
            if f.get("type") != "promise" or f.get("superseded_by") or not due or not first <= due <= last:
                continue
            items.append(CalendarItem(
                type="promise_due", id=f["id"], date=due, company=memory.company_name, title=f.get("content", ""),
                owner_id=memory.owner_user_id, owned_by_me=memory.owner_user_id == user.id,
                conversation_id=f.get("conversation_id"), promise_owner=f.get("owner"),
                status=f.get("status"), due_text=f.get("due_text"),
            ))
    items.sort(key=lambda i: (i.date, i.type == "promise_due", i.occurred_at.isoformat() if i.occurred_at else ""))
    return CalendarResponse(items=items)


async def list_next_actions(user: User, session: AsyncSession, now: datetime) -> NextActionListResponse:
    today = now.astimezone(KST).date().isoformat()
    actions = []
    for memory in await list_customer_memories(session, [user.id]):
        for f in _open_my_promises(memory.state):
            due = _valid_date(f.get("due_at"))
            actions.append(NextAction(
                fact_id=f["id"], company=memory.company_name, conversation_id=f["conversation_id"],
                content=f.get("content", ""), due_at=f.get("due_at"), due_text=f.get("due_text"),
                overdue=bool(due and due < today),
            ))
    # Dated first, earliest due first; undated last (as ai timeline "upcoming").
    actions.sort(key=lambda a: (_valid_date(a.due_at) is None, _valid_date(a.due_at) or ""))
    return NextActionListResponse(actions=actions)


async def get_relationship_graph(
    company: str, user: User, session: AsyncSession, ai_client: AIServiceClient,
) -> dict[str, Any]:
    shared = await _shared_ids(session, user)
    found = [(m, s) for m, s in await _visible_memories(session, user, shared) if m.company_name == company]
    if not found:
        raise AppError(status_code=404, code="MEMORY_NOT_FOUND", message="고객사 대화 기억을 찾을 수 없습니다.")
    # shortcut: own memory first, else the latest teammate's shared part; no merging across owners
    # (person/fact ids may repeat between owners). Merge with renamed ids if the screen needs all.
    found.sort(key=lambda ms: (ms[0].owner_user_id != user.id, -ms[0].update_at.timestamp()))
    return unwrap_ai_data(await ai_client.build_memory_graph(found[0][1], company))
