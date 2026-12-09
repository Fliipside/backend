from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


RecordId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,100}$")]
Title = Annotated[str, StringConstraints(min_length=1, max_length=200)]
Summary = Annotated[str, StringConstraints(max_length=4000)]


class RecordFields(BaseModel):
    need: Summary
    price: Summary
    promise: Summary
    timing: Summary
    signal: Summary
    decision: Summary


class TranscriptLine(BaseModel):
    time: Annotated[str, StringConstraints(max_length=20)]
    speaker: Title
    text: Summary


class TeamRecordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: int = Field(ge=1, le=2**31 - 1)
    title: Title
    date: date
    kind: Literal["미팅", "통화"]
    fields: RecordFields
    lines: list[TranscriptLine] = Field(default_factory=list, max_length=1000)


class TeamRecordResponse(TeamRecordRequest):
    record_id: RecordId
    owner_id: UUID
    owned_by_me: bool
    owner_nickname: str
    customer_company: str
    customer_name: str


class TeamRecordListResponse(BaseModel):
    team_member: bool
    records: list[TeamRecordResponse]
