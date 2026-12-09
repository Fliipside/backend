from base64 import b64decode, urlsafe_b64encode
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


class TeamRecordContent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: int = Field(ge=1, le=2**31 - 1)
    title: Title
    date: date
    kind: Literal["미팅", "통화"]
    fields: RecordFields


class TeamRecordRequest(TeamRecordContent):
    lines: list[TranscriptLine] = Field(default_factory=list, max_length=1000)


class TeamRecordSummary(TeamRecordContent):
    record_id: RecordId
    owner_id: UUID
    owned_by_me: bool
    owner_nickname: str
    customer_company: str
    customer_name: str


class TeamRecordResponse(TeamRecordSummary):
    lines: list[TranscriptLine]


class TeamRecordListResponse(BaseModel):
    team_member: bool
    records: list[TeamRecordSummary]
    next_cursor: str | None


class TeamRecordCursor(BaseModel):
    date: date
    owner_id: UUID
    record_id: RecordId

    def encode(self) -> str:
        return urlsafe_b64encode(self.model_dump_json().encode()).decode().rstrip("=")

    @classmethod
    def decode(cls, value: str) -> "TeamRecordCursor":
        raw = b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        return cls.model_validate_json(raw)
