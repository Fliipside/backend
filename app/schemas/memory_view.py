from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class CalendarItem(BaseModel):
    # interaction: a meeting or call; promise_due: the due date of a promise in the memory
    type: Literal["interaction", "promise_due"]
    id: str  # interaction id or fact id
    date: date  # Korean day
    company: str
    title: str  # interaction title or promise content
    owner_id: UUID
    owned_by_me: bool
    kind: str | None = None  # interaction only: meeting / call
    occurred_at: datetime | None = None  # interaction only
    conversation_id: str | None = None  # promise only: where it was made (= interaction id)
    promise_owner: Literal["me", "customer"] | None = None  # promise only: who must act
    status: Literal["open", "done"] | None = None  # promise only
    due_text: str | None = None  # promise only


class CalendarResponse(BaseModel):
    items: list[CalendarItem]


class NextAction(BaseModel):
    fact_id: str
    company: str
    conversation_id: str
    content: str
    due_at: str | None
    due_text: str | None
    overdue: bool


class NextActionListResponse(BaseModel):
    actions: list[NextAction]
